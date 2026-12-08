# daidai-panel-aligo-backup

把呆呆面板（[linzixuanzz/daidai-panel](https://github.com/linzixuanzz/daidai-panel)）的数据目录打包，上传到阿里云盘。
清理策略与 [qinglong-backup-v4](https://github.com/CoverUp137/qinglong-backup-v4) 一致：压缩前先清本地旧包，云端按天保留、数量兜底。

## 一、拉取

```bash
git clone git@github.com:CoverUp137/daidai-panel-aligo-backup.git
```

或者只把脚本下到面板的脚本目录：

```bash
cd /root/daidai/scripts          # 换成你自己的数据目录/scripts
wget https://raw.githubusercontent.com/CoverUp137/daidai-panel-aligo-backup/main/daidai-panel-aligo-backup.py
```

数据目录就是 compose 里挂给 `/app/Dumb-Panel` 的那个宿主目录。

## 二、使用

1. 装依赖：面板「依赖管理」里加 `aligo`，或

```bash
docker exec -it daidai-panel pip install aligo
```

2. 新建任务，命令填 `task daidai-panel-aligo-backup.py`，定时规则 `0 2 * * *`
3. 首次运行会打印扫码链接，用阿里云盘 App 扫一下，凭证随后自动保存

## 三、变量

写在数据目录根下的 `config.sh`（容器内即 `/app/Dumb-Panel/config.sh`），全部可选，不写就用默认值：

```bash
export DD_KEEP_DAYS=30
export DD_MAX_FILES=0
export DD_KEEP_LOCAL=1
export DD_PREFIX=daidai-panel
export DD_ALI_FOLDER=daidai-panel-backups
export DD_BACKUPS_PATH=backups
export DD_EXTRA_EXCLUDE=
```

| 变量 | 默认 | 说明 |
|---|---|---|
| `DD_KEEP_DAYS` | `30` | 云端按天保留，`<=0` 不按天清 |
| `DD_MAX_FILES` | `0` | 云端数量兜底，`0` 不限；上传前校验，设 N 则上传后是 N+1 |
| `DD_KEEP_LOCAL` | `1` | `1`=本地留当次包；`0`=上传后不留 |
| `DD_PREFIX` | `daidai-panel` | 包名前缀：`daidai-panel_20261209_020000.tar.gz` |
| `DD_ALI_FOLDER` | `daidai-panel-backups` | 云盘目录名 |
| `DD_BACKUPS_PATH` | `backups` | 本地备份目录，相对数据目录 |
| `DD_EXTRA_EXCLUDE` | 空 | 追加排除，见下 |
| `DD_EXCLUDE_NAMES` | `logs,backups` | 覆盖默认排除名单，一般不用 |

`DD_EXTRA_EXCLUDE` 三种写法，路径相对数据目录（不用写 `Dumb-Panel/`），分隔符逗号/空格/中文逗号都行：

- 目录名 `cache` → 任意层级同名目录都跳过
- 路径 `scripts/debug` → 只跳过这个目录及其子树
- 通配 `scripts/data_*` → 结尾 `*` 前缀匹配

注释请单独占一行。

## 说明

- 备份目录 `backups/` 与面板自带备份共用，脚本会清掉其中所有 `*.tar.gz`（面板自己生成的是 `.tgz`/`.enc`，不受影响）
- 没有 `notify` 模块，推送请用面板任务的通知渠道
- `aligo` 的登录凭证存在容器内，重建容器需要重新扫码
