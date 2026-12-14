# RoamKeep

**用原来的播放器听新歌，喜欢的才留进 Navidrome 曲库。**

Navidrome 可以从已有曲库里推荐音乐，ListenBrainz 也能告诉你下一首值得听什么。但一首库外的歌，光出现在推荐清单里，还不能在 Navidrome 里播放。通常你得自己找音源、保存文件、扫描入库；听完不喜欢，还得回头清理。

RoamKeep 把这段接起来，让你**先听，再决定留不留**：

1. **先放进发现库。** 读取 ListenBrainz 的每周推荐，复用库内已有的录音；对找得到可保存完整音频的库外歌曲，先缓存，不直接放进正式库。
2. **用原来的播放器听。** 箭头音乐等客户端直接连接 Navidrome，打开「RoamKeep · 发现」就能听这批歌。原生漫游也可能选中它们，但不强行插歌。
3. **点红心才留。** 对缓存曲目点红心，RoamKeep 就把文件移入正式库。未收藏的缓存默认满 7 天后可清理；当前发现歌单中的歌曲和正在播放的歌曲暂不删除。

不换播放器、不加网关、不读取 `navidrome.db`。RoamKeep 只通过 Subsonic API 和你配置的目录工作。

## 快速部署

需要 Navidrome、已有 **Weekly Exploration** 歌单的 ListenBrainz 账号和 Docker Compose 2.20+。播放记录由 Navidrome 同步至 ListenBrainz；RoamKeep 只需 `LISTENBRAINZ_USER`，不需要该账号的令牌。

1. **映射目录。** 准备两个可写、互不嵌套的目录，由同一 Navidrome 实例扫描。可分为两个库，原有音乐不用搬。下例中，正式库扫描 `/music`，只把新收藏放进 `/music/Library`：

   | 用途 | 宿主机实际目录 | Navidrome 看到的目录 |
   |---|---|---|
   | 发现缓存 | `DISCOVERY_HOST_DIR=/volume1/Discovery` | `NAVIDROME_DISCOVERY_DIR=/discovery` |
   | 正式归档 | `LIBRARY_HOST_DIR=/volume1/Music/Library` | `NAVIDROME_LIBRARY_DIR=/music/Library` |

2. **设置 Navidrome。** 开启真实路径报告（`navidrome.toml` 中设 `Subsonic.DefaultReportRealPath = true`）。箭头音乐使用的账号需能访问两个目录并发起扫描。
3. **配置 RoamKeep。** 首次部署复制 [`.env.example`](.env.example) 为项目根目录的 `.env`。按实际挂载填写上表，设置 `NAVIDROME_URL`（容器能访问的 Navidrome 地址）、`NAVIDROME_USER`、`NAVIDROME_PASSWORD` 和 `LISTENBRAINZ_USER`。不要照搬开发机的测试配置。
4. **NAS 部署。** 将 [compose.example.yaml](compose.example.yaml) 在 NAS 部署目录中保存为 `compose.yaml`，与 `.env` 放在一起。在 `.env` 的 `ROAMKEEP_IMAGE` 中换成实际的 Docker Hub 小写用户名。私有镜像需先在 NAS 执行 `docker login`，使用只读令牌。

   ```sh
   mkdir -p inbox state
   docker compose pull
   docker compose up -d
   docker compose logs -f roamkeep
   ```

5. **连接箭头音乐。** 直接使用 Navidrome 原地址和账号。

NAS 默认拉取 RoamKeep 和 `guohuiyuan/go-music-api:latest`，不开放端口。已有独立音源时设 `COMPOSE_PROFILES=` 并修改 `GO_MUSIC_API_URL`。更新时重复 `pull` 和 `up -d`，保留 `state/`。要本地构建，用 `docker build -t roamkeep:dev .`，把 `ROAMKEEP_IMAGE` 临时设为 `roamkeep:dev`，再用同一份 Compose 文件启动。

## 自动发布到 Docker Hub

1. 在 Docker Hub 创建 `roamkeep` 仓库，选择可见性，生成有读写权限的访问令牌。
2. 在 GitHub 仓库 **Settings → Secrets and variables → Actions → Repository secrets** 添加 `DOCKERHUB_USERNAME`（用户名）和 `DOCKERHUB_TOKEN`（令牌）。不要把令牌写入项目。
3. 推送 `main` 自动测试并发布 `latest`；推送两段式版本标签（如 `v0.1`）发布同名版本。两者均提供 `sha-<完整提交哈希>`，支持 Linux amd64 和 arm64。PR 只测试和构建，不发布。构建使用 GitHub Actions 的 Docker 层缓存。要固定版本，将 NAS 的 `ROAMKEEP_IMAGE` 改为已发布的版本标签。

## 从推荐到归档

**1. 刷新推荐。** 启动时读取 Weekly Exploration，此后每 12 小时刷新一次（`REFRESH_MINUTES=720`）。按录音 MBID 去重，复用已确认的库内录音。`DISCOVERY_LIMIT=0` 表示不限；正整数只限制每轮新增量，不保证命中数。

**2. 选择音源。** go-music-api 默认按酷我、咪咕、网易云、QQ 查找（`GO_MUSIC_SOURCES=kuwo,migu,netease,qq`）。歌名允许模糊匹配，歌手名规范化后必须一致。专辑和推荐时长只影响同一渠道内的排序，因此可能听到同一歌手的现场版或混音版。

优先使用通过校验的原生 FLAC，否则保留首个可用的完整版本。跳过试听、受限和无效音轨；只保存有权下载的内容。按**所选音源**标注的时长校验并完整解码，保留实际版本的标签，尽量补齐 FLAC/MP3 封面和同名 `.lrc` 歌词。

**3. 发布与漫游。** 缓存文件经 Navidrome 扫描并确认曲目 ID 后，RoamKeep 用本期可播放曲目替换「RoamKeep · 发现」的内容；无结果时保留原歌单。刷新歌单本身不删文件。

「音乐漫游」沿用客户端和 Navidrome 的原生选歌逻辑，新收录的歌曲可能进入队列，但不强制每次都出现。想直接试听本期所有结果，打开「RoamKeep · 发现」歌单。

**4. 红心归档。** 默认每 60 秒检查红心（`ARCHIVE_SECONDS=60`）。核对曲目 ID 和缓存路径后，连同歌词一起移库。同名不覆盖，跨卷先校验副本再移除源文件。重新扫描后核对原 ID、目标路径和播放次数；身份核对失败时尝试回退。

归档模板 `ARCHIVE_PATH_FORMAT={album_artist} - {album}/{title}` 自动保留扩展名。缺专辑歌手时用歌曲艺人。可另用 `{artist}`、`{track}`、`{disc}`、`{track_prefix}`；默认不加曲序、不额外查询 MusicBrainz（`ARCHIVE_LOOKUP_RELEASE=0`）。修改模板不重命名已归档文件。

**5. 清理缓存。** 每小时检查一次，默认从发现库收录起保留 7 天（`DISCOVERY_RETENTION_DAYS=7`，设为 `0` 关闭）。跳过红心、当前发现歌单和 Navidrome 报告的正在播放曲目。只清理 RoamKeep 管理的过期缓存和配套歌词，**直接删除，不进回收站**。个人歌单不能替代红心；要永久保留请点红心。正式库不参与清理。

## 运行与核查

同一份 `state/` 只运行一个 `run`，升级时保留该目录。修改 `.env` 后用 `docker compose up -d` 重新加载。

```sh
docker compose exec roamkeep python -m roamkeep --version         # 查看版本
docker compose exec roamkeep python -m roamkeep refresh           # 刷新推荐
docker compose exec roamkeep python -m roamkeep archive           # 检查红心
docker compose exec roamkeep python -m roamkeep cleanup --dry-run # 预览清理
```

- `refresh: candidates=50 known=6 ... no_audio=30 ... new=14`：本轮 50 首候选中，6 首已记录，30 首未取得合格音频，14 首新增。随后 `published 20 recommendations (14 new)` 表示实际发布 20 首。
- `archived` 表示已完成移库核对。客户端看不到缓存歌曲时，确认该账号可以访问发现库，以及 Navidrome 已完成扫描。
- 本机开发需 Python 3.12 和 PATH 中的 FFmpeg、FFprobe，无额外 Python 包。使用项目根目录的 `.env`；运行 `python -m roamkeep run`。后台不监听任何端口，沿用既有发现目录、正式目录及 `state/`。

## 测试

GitHub Actions 运行 `python -m unittest discover -s tests`。如果手头已有 Navidrome 0.65.0 程序，可将其路径设为 `NAVIDROME_TEST_BIN`，再运行 `python tests/run_e2e.py`，验证推荐、取流、移库和清理。联测使用合成音频，不下载测试程序，也不连接正式 NAS。CI 不额外安装 FFmpeg；没有 FFmpeg / FFprobe 时会跳过依赖它们的单测。联测需要两者。
