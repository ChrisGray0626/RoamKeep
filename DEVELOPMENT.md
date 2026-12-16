# 开发说明

## 本地运行

本机运行 RoamKeep 需要 uv，以及 PATH 中可用的 FFmpeg 和 FFprobe。uv 按 `.python-version` 选择 Python，按 `uv.lock` 安装依赖。只跑容器测试时，需要 Docker Compose，音频工具由镜像提供。

在项目目录启动 Docker 版 Navidrome 和 go-music-api。

```sh
docker compose -f compose.dev.yaml up -d --wait
uv sync --locked
```

首次启动时，打开 [本机 Navidrome](http://127.0.0.1:4533) 创建初始管理员，再添加路径为 `/library` 的音乐库。开发环境的两个音乐库和 Navidrome 数据都在 `.dev` 下，其中 `.dev/navidrome` 挂载到容器的 `/data`。

启动 RoamKeep 前，先用本机 Navidrome 管理员账号在 **设置 → 播放器 → 创建** 中添加播放器。名称可自定。启用 **Report Real Path**，保存前复制绑定到该账号的 API Key。将 `.env.example` 复制为项目根目录的 `.env`，填写 `NAVIDROME_API_KEY` 和 ListenBrainz 用户名。示例地址已指向本机 Docker 端口。账号权限见 [部署说明](README.md#部署)。

从项目目录运行时，RoamKeep 会使用以下默认路径。

| 用途 | 默认路径 |
|---|---|
| 发现库 | 本机 `.dev/discovery`，Navidrome 容器内 `/discovery` |
| 正式库 | 本机 `.dev/library`，Navidrome 容器内 `/library` |
| 暂存和状态 | `.dev/roamkeep`，由 RoamKeep 创建 |

`python-dotenv` 读取 `.env`。进程环境变量优先，文件中的 `${变量名}` 保留原样。目录和运行参数沿用默认值即可，自定义选项见 [README](README.md#可选配置)。

```sh
uv run --locked python -m roamkeep run
```

音乐目录需要支持硬链接。跨卷归档会先在目标卷复制并核对 SHA-256，再删除源文件。

## 本地 Docker 镜像

构建本地镜像：

```sh
docker build -t chrisgray0626/roamkeep:dev .
```

复制 `compose.example.yaml` 为本机的 `compose.yaml`，将 RoamKeep 的镜像标签改为 `dev`，再按本机路径和 API Key 编辑 Compose 配置后运行 `docker compose up -d`。

## 测试

在项目目录构建测试镜像并运行单元测试和端到端主流程。

```sh
docker compose -f tests/compose.yaml up --build --abort-on-container-exit --exit-code-from checks
docker compose -f tests/compose.yaml down --volumes
```

单元测试覆盖音源匹配、归档和缓存清理。端到端用例使用模拟推荐、模拟音源和真实 Navidrome，验证发现歌单、收藏归档、歌词和播放次数。测试使用独立的 Docker 卷，`down --volumes` 会清理这些卷。

## 代码结构

| 文件 | 职责 |
|---|---|
| `roamkeep/cli.py`、`roamkeep/app.py` | 命令入口与应用组装 |
| `roamkeep/discovery/` | 读取推荐、匹配和下载录音、暂存、扫描并更新发现歌单 |
| `roamkeep/archive/` | 收藏归档、MusicBrainz 发行版信息、正式库路径和移库回滚 |
| `roamkeep/cleanup/` | 判断过期曲目、检查保护条件并清理缓存 |
| `roamkeep/workflow/` | 启动任务、安排运行间隔和处理退出 |
| `roamkeep/common/` | 跨业务复用的 Navidrome 接口、路径映射、状态库以及音频和文件操作 |
| `roamkeep/constants.py` | 集中管理运行默认值和状态路径前缀 |

发现模块的 `recommendation/` 和 `download/` 分别接入 ListenBrainz 和 go-music-api。两者与发现任务共用的数据类和接口放在 `discovery/types.py`，由 `app.py` 组装。

子目录直接由 Python 发现，无需空的 `__init__.py`。阅读实现时先看模块的入口或类的主要方法，具体的校验和 I/O 辅助函数在后面。

刷新阶段先下载和暂存音频，再持有共享任务锁发布文件、扫描和更新歌单。归档与清理共用这把锁，避免同时操作同一批文件。归档会在移库前记录目标路径，以便下次运行继续处理未完成的移动。

## 发布到 Docker Hub

此部分供项目维护者使用。镜像仓库是 [`chrisgray0626/roamkeep`](https://hub.docker.com/r/chrisgray0626/roamkeep)。在 GitHub 仓库 **Settings → Secrets and variables → Actions → Repository secrets** 中配置 `DOCKERHUB_USERNAME=chrisgray0626` 和 `DOCKERHUB_TOKEN`。

版本号以 `pyproject.toml` 为准。在项目目录执行 `uv version <版本号> --no-sync`，uv 会一起更新项目版本和 `uv.lock`。程序从 `pyproject.toml` 读取版本。

发布新版本时，同步更新 `pyproject.toml`、`uv.lock` 中的项目版本和 `.github/workflows/docker.yml` 中的 `DOCKER_VERSION`（例如 `v0.3`）。推送 `main` 后，工作流会运行测试并发布 `latest` 及该版本标签。镜像支持 Linux amd64 和 arm64。Pull Request 只运行测试和镜像构建。工作流使用 GitHub Actions Docker 层缓存。
