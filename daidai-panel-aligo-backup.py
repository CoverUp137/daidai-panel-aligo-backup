#!/usr/bin/env python3
# coding: utf-8
'''
cron: 0 2 * * *
new Env('daidai-panel备份');

呆呆面板备份到阿里云盘（清理策略同 qinglong-backup v4）

变量：
  DD_KEEP_DAYS      云端保留天数，默认 30；<=0 表示不按天数清理
  DD_MAX_FILES      云端数量兜底上限，默认 0（不限制）
  DD_KEEP_LOCAL     1=上传成功后本地只留当次包（默认）；0=上传后本地不留包
  DD_PREFIX         备份文件名前缀，默认 daidai-panel
  DD_ALI_FOLDER     云盘备份目录，默认 daidai-panel-backups
  DD_BACKUPS_PATH   本地备份目录，相对数据目录，默认 backups
                     （即 /app/Dumb-Panel/backups）
  DD_EXCLUDE_NAMES  覆盖默认排除名单（慎用），默认 logs,backups
  DD_EXTRA_EXCLUDE  追加排除（推荐用这个），支持三种写法：
                      目录名  debug            → 任意层级同名目录都排除
                      路径    scripts/debug    → 只排除该路径（相对数据目录）
                      通配    scripts/data_*   → 结尾 * 表示前缀匹配
                    分隔符：英文逗号 / 空格 / 分号 / 中文逗号、顿号
'''
import calendar
import logging
import os
import re
import sys
import tarfile
import time

from aligo import Aligo

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)

try:
    from notify import send
except Exception:
    send = None
    logger.info("无推送文件")


def env(key, default=None):
    v = os.environ.get(key)
    if v is None:
        return default
    v = v.split('#', 1)[0].strip()      # 面板解析 config.sh 不会去掉行尾注释，这里兜底
    return default if v == '' else v


def split_names(s):
    """分隔符：英文逗号/空格/分号/竖线 + 中文逗号、顿号、分号"""
    return [n.strip().strip('/') for n in re.split(r'[,\s，、;；|]+', s) if n.strip()]


# ==================== 呆呆面板适配配置 ====================
# 呆呆面板数据目录（Docker 内默认 /app/Dumb-Panel）
DD_DATA_DIR = '/app/Dumb-Panel'

# 本地备份目录（相对数据目录，默认在 /app/Dumb-Panel/backups/）
DD_BACKUPS_PATH = env('DD_BACKUPS_PATH', 'backups')
# 备份文件名前缀
DD_PREFIX = env('DD_PREFIX', 'daidai-panel')
# 阿里云盘备份目录名
DD_ALI_FOLDER = env('DD_ALI_FOLDER', 'daidai-panel-backups')

# 云端旧备份保留天数，<=0 表示不按天数清理
DD_KEEP_DAYS = int(env('DD_KEEP_DAYS', '30'))
# 云端数量兜底上限，0 = 不限制
DD_MAX_FILES = int(env('DD_MAX_FILES', '0'))
# 上传成功后本地留档：1=只留当次那一份（默认）；0=上传后不留包
DD_KEEP_LOCAL = str(env('DD_KEEP_LOCAL', '1')).lower()

# 默认排除名单（logs 任务执行日志通常很大，backups 避免循环备份）
DD_EXCLUDE_NAMES = ['logs', 'backups']
if env('DD_EXCLUDE_NAMES'):
    DD_EXCLUDE_NAMES = split_names(env('DD_EXCLUDE_NAMES'))
    logger.info('检测到 DD_EXCLUDE_NAMES：覆盖默认排除名单')

# 追加排除：目录名 / 相对路径 / 前缀通配
_EXCLUDE = list(DD_EXCLUDE_NAMES)
if env('DD_EXTRA_EXCLUDE'):
    _extra = split_names(env('DD_EXTRA_EXCLUDE'))
    _EXCLUDE += [e for e in _extra if e not in _EXCLUDE]
    logger.info(f'DD_EXTRA_EXCLUDE 追加排除: {_extra}')

# 备份目录自身必须排除，否则历史备份包会被打进新包
for _p in DD_BACKUPS_PATH.split('/'):
    if _p and _p not in _EXCLUDE:
        _EXCLUDE.append(_p)

# 不含 '/' 的按目录名匹配，含 '/' 的按相对路径匹配
NAME_EXCLUDES = [n for n in _EXCLUDE if '/' not in n]
PATH_EXCLUDES = [n for n in _EXCLUDE if '/' in n]
# ======================================================

_TS_RE = re.compile(r'_(\d{8})_(\d{6})\.tar\.gz$')
ali = None


def _name_match(comp):
    """目录名匹配，支持尾部通配 data_*"""
    for n in NAME_EXCLUDES:
        if n == comp:
            return True
        if n.endswith('*') and comp.startswith(n[:-1]):
            return True
    return False


def _path_match(rel):
    """相对路径匹配（相对数据目录），支持尾部通配 scripts/data_*"""
    for e in PATH_EXCLUDES:
        if e.endswith('*'):
            if rel.startswith(e[:-1]):
                return True
        elif rel == e or rel.startswith(e + '/'):
            return True
    return False


def _exclude_filter(tarinfo, prefix):
    """递归过滤：任意一层命中目录名，或相对路径命中路径规则，就跳过整棵子树"""
    name = tarinfo.name.replace('\\', '/')
    rel = name[len(prefix):] if (prefix and name.startswith(prefix)) else name
    rel = rel.strip('/')
    if not rel:
        return tarinfo
    for p in rel.split('/'):
        if _name_match(p):
            return None
    if _path_match(rel):
        return None
    return tarinfo


def make_targz(output_filename, source_dir):
    """压缩为 tar.gz，保留 Dumb-Panel/ 顶层结构，返回 bool"""
    prefix = source_dir.strip('/') + '/'
    try:
        with tarfile.open(output_filename, 'w:gz') as tar:
            for p in sorted(os.listdir(source_dir)):
                full = os.path.join(source_dir, p)
                if os.path.isdir(full) and (_name_match(p) or _path_match(p)):
                    logger.info(f'跳过排除目录: {p}/')
                    continue
                if os.path.isfile(full) and p.endswith('.tar.gz'):
                    logger.info(f'跳过顶层压缩包: {p}')
                    continue
                tar.add(full, filter=lambda ti: _exclude_filter(ti, prefix))
        return True
    except Exception as e:
        logger.info(f'压缩失败: {e}')
        return False


def cleanup_local(backup_dir):
    """压缩前：删除本地全部旧备份包"""
    olds = sorted(n for n in os.listdir(backup_dir) if n.endswith('.tar.gz'))
    for n in olds:
        fp = os.path.join(backup_dir, n)
        try:
            os.remove(fp)
            logger.info('已删除本地旧备份: %s' % fp)
        except Exception as e:
            logger.info(f'本地删除失败: {fp} ({e})')
    logger.info(f'本地旧备份清理完成，共删除 {len(olds)} 个')


def cloud_backup_time(f):
    """云盘文件时间：优先文件名里的时间戳，其次 created_at / updated_at（UTC）"""
    m = _TS_RE.search(f.name)
    if m:
        try:
            return time.mktime(time.strptime(f'{m.group(1)}_{m.group(2)}', '%Y%m%d_%H%M%S'))
        except Exception:
            pass
    for attr in ('created_at', 'updated_at'):
        s = getattr(f, attr, None)
        if s:
            try:
                return calendar.timegm(time.strptime(s[:19], '%Y-%m-%dT%H:%M:%S'))
            except Exception:
                pass
    return time.time()


def list_cloud_backups(remote_folder):
    """列出云盘备份目录下的 tar.gz"""
    files = ali.get_file_list(parent_file_id=remote_folder.file_id)
    return [f for f in files if f.name.endswith('.tar.gz')]


def trash_cloud(f):
    try:
        ali.move_file_to_trash(file_id=f.file_id)
        logger.info('已删除云盘旧备份: %s' % f.name)
        return True
    except Exception as e:
        logger.info(f'云盘删除失败: {f.name} ({e})')
        return False


def cleanup_cloud(remote_folder):
    """按 DD_KEEP_DAYS 删云端旧备份；DD_MAX_FILES>0 时再兜底限制数量"""
    if DD_KEEP_DAYS <= 0 and not DD_MAX_FILES:
        logger.info('云端清理已关闭（DD_KEEP_DAYS<=0 且未设数量上限）')
        return

    try:
        backups = list_cloud_backups(remote_folder)
    except Exception as e:
        logger.info(f'读取云盘目录失败，跳过云端清理: {e}')
        return

    backups.sort(key=cloud_backup_time)
    logger.info(f'云盘现有备份 {len(backups)} 个')

    keep = []
    deadline = time.time() - DD_KEEP_DAYS * 86400
    for f in backups:
        if DD_KEEP_DAYS > 0 and cloud_backup_time(f) < deadline:
            logger.info(f'云盘备份已超过 {DD_KEEP_DAYS} 天，准备删除: {f.name}')
            trash_cloud(f)
        else:
            keep.append(f)

    if DD_MAX_FILES and len(keep) > DD_MAX_FILES:
        for f in keep[:len(keep) - DD_MAX_FILES]:
            logger.info(f'超过云端数量上限 {DD_MAX_FILES}，准备删除: {f.name}')
            trash_cloud(f)
        keep = keep[len(keep) - DD_MAX_FILES:]

    logger.info(f'云端清理完成，保留 {len(keep)} 个'
                + (f'（{DD_KEEP_DAYS} 天内）' if DD_KEEP_DAYS > 0 else ''))


def show(qr_link: str):
    """打印二维码链接"""
    logger.info('请手动复制以下链接，打开阿里网盘App扫描登录')
    # cf自建QR扫码 看这里 https://github.com/i207M/qr-code-worker
    logger.info(f'https://qr.7271.dpdns.org/api/qrcode/code?text={qr_link}')


def start():
    """开始备份"""
    data_dirname = os.path.basename(DD_DATA_DIR.rstrip('/'))
    backup_dir = os.path.join(DD_DATA_DIR, DD_BACKUPS_PATH)
    os.makedirs(backup_dir, exist_ok=True)

    logger.info(f'呆呆面板备份 | 备份目录: {backup_dir} | 云端保留: {DD_KEEP_DAYS} 天 | '
                f'云端数量上限: {DD_MAX_FILES or "不限制"} | 本地: '
                + ('保留当次一份' if DD_KEEP_LOCAL in ('1', 'true', 'yes') else '上传后不留'))
    logger.info(f'排除目录名: {NAME_EXCLUDES}')
    if PATH_EXCLUDES:
        logger.info(f'排除路径  : {PATH_EXCLUDES}')

    # ① 压缩前先删本地全部旧包
    cleanup_local(backup_dir)

    # ② 清云端超过保留天数的旧包
    remote_folder = ali.get_folder_by_path(DD_ALI_FOLDER)
    if remote_folder is None:
        logger.info(f'云盘未找到目录 {DD_ALI_FOLDER}，尝试创建...')
        remote_folder = ali.get_folder_by_path(DD_ALI_FOLDER, create_folder=True)
    cleanup_cloud(remote_folder)

    # ③ 压缩
    logger.info('将呆呆面板所需数据目录进行压缩...')
    now_time = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    package_name = f'{DD_PREFIX}_{now_time}.tar.gz'
    package_path = os.path.join(backup_dir, package_name)
    logger.info(f'创建备份文件: {package_path}')

    parent = os.path.dirname(DD_DATA_DIR.rstrip('/'))
    os.chdir(parent)
    if not make_targz(package_path, data_dirname):
        if send:
            try:
                send('【呆呆面板自动备份】', '备份压缩失败,请检查日志')
            except Exception:
                logger.info("通知发送失败")
        sys.exit(1)

    size_mb = os.path.getsize(package_path) / 1024 / 1024
    logger.info(f'备份文件压缩完成（{size_mb:.1f} MB）...开始上传至阿里云盘')

    # ④ 上传
    ali.sync_folder(f'{backup_dir}/', flag=True, remote_folder=remote_folder.file_id)

    # ⑤ 上传成功后按 DD_KEEP_LOCAL 决定本地是否留档
    if DD_KEEP_LOCAL in ('1', 'true', 'yes'):
        logger.info(f'DD_KEEP_LOCAL=1，本地保留当次备份包: {package_path}')
    else:
        try:
            os.remove(package_path)
            logger.info(f'上传成功，已删除本地备份包（DD_KEEP_LOCAL=0）: {package_path}')
        except Exception as e:
            logger.info(f'本地备份包删除失败: {package_path} ({e})')

    message_up_time = time.strftime("%Y年%m月%d日 %H时%M分%S秒", time.localtime())
    text = f'已备份至阿里云盘:\n{DD_ALI_FOLDER}/{package_name}\n' \
           f'\n备份大小:\n{size_mb:.1f} MB\n' \
           f'\n备份完成时间:\n{message_up_time}\n' \
           f'\n云端保留最近 {DD_KEEP_DAYS} 天\n' \
           f'\n呆呆面板数据备份完成！'
    if send:
        try:
            send('【呆呆面板自动备份】', text)
        except Exception:
            logger.info("通知发送失败")
    logger.info('---------------------备份完成---------------------')


if __name__ == '__main__':
    nowtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    logger.info('---------' + nowtime + ' 呆呆面板备份程序开始执行------------')

    # 数据目录检测
    if os.path.exists(DD_DATA_DIR):
        logger.info(f'检测到呆呆面板数据目录 {DD_DATA_DIR}')
    elif os.path.exists(f'./{os.path.basename(DD_DATA_DIR)}'):
        DD_DATA_DIR = os.path.abspath(f'./{os.path.basename(DD_DATA_DIR)}')
        logger.info(f'使用当前目录下的 Dumb-Panel: {DD_DATA_DIR}')
    else:
        logger.info('错误：未找到呆呆面板数据目录')
        if send:
            try:
                send('【呆呆面板自动备份】', '未找到数据目录，备份失败')
            except Exception:
                logger.info("通知发送失败")
        sys.exit(1)

    logger.info('登录阿里云盘')
    try:
        ali = Aligo(level=logging.INFO, show=show)
    except Exception:
        logger.info('登录失败')
        if send:
            try:
                send('【呆呆面板自动备份】', '阿里网盘登录失败,请手动重新运行本脚本登录')
            except Exception:
                logger.info("通知发送失败")
        sys.exit(1)

    start()
    sys.exit(0)
