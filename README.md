# RoamKeep

在 Navidrome 的发现歌单试听库外推荐，点收藏后入库。

RoamKeep 定期读取 ListenBrainz 的 **Weekly Exploration**，通过 go-music-api 获取可用音频，再将曲目加入 Navidrome 的「RoamKeep·Discovery」歌单。用现有播放器试听，收藏想留下的曲目，RoamKeep 就会把它归档到正式音乐库。未收藏的曲目退出当前发现歌单后，会在满足保留条件时自动清理。

## 部署

### 开始前

- Navidrome v0.65.0 或更高版本。用于试听和收藏的账号需要有管理员权限，并能访问发现库和正式库。
- 一个已有公开 **Weekly Exploration** 歌单的 ListenBrainz 账号。播放记录由 Navidrome 同步到 ListenBrainz。 [Navidrome 音乐发现文档](https://www.navidrome.org/docs/usage/integration/discover-music/)
- Docker Compose，以及已存在的发现目录和正式归档目录。两个目录都需要可写，并支持在各自的文件系统内创建硬链接。

### 安装

1. 准备发现目录、正式归档目录和状态目录。三个目录互不嵌套，发现目录和正式归档目录也应放在 Navidrome 原有音乐目录之外，避免重复扫描。
2. 将下面的挂载添加到 **Navidrome 服务**，用实际宿主机目录替换占位符，再在 **设置 → 音乐库** 添加 `/discovery` 和 `/library`。Navidrome 使用只读挂载，RoamKeep 对同一对宿主机目录使用可写挂载。

   ```yaml
   volumes:
     - "/REPLACE_WITH_DISCOVERY_DIRECTORY:/discovery:ro"
     - "/REPLACE_WITH_LIBRARY_DIRECTORY:/library:ro"
   ```

3. 启动 RoamKeep 前，先用平时点收藏的 Navidrome 账号登录。该账号需要能访问两个音乐库，并拥有管理员权限，才能调用 `startScan` 扫描新曲目。可在 **设置 → 用户** 中确认账号的 **管理员** 选项。Navidrome 首次安装时创建的第一个账号是管理员。
4. 在 Navidrome 的 **设置 → 播放器 → 创建** 中添加播放器。名称可自定，例如 `RoamKeep`，以后改名也无需更新 RoamKeep 配置。启用 **Report Real Path**，让 RoamKeep 能按接口返回的真实路径核对曲目。保存前复制生成的 API Key。Key 绑定到这个播放器及当前登录的账号，RoamKeep 会以该账号读取收藏和管理发现歌单。
5. 将 [compose.example.yaml](compose.example.yaml) 复制为 `compose.yaml`。按示例替换三个宿主机目录，音乐目录的宿主机路径要与 Navidrome 挂载的一致。填写 `NAVIDROME_URL` 和 `LISTENBRAINZ_USER`，将刚复制的 Key 填入 `NAVIDROME_API_KEY`，再启动 RoamKeep。默认音源服务随 Compose 启动，容器内可通过 `http://go-music-api:8080` 访问。

   ```sh
   docker compose pull
   docker compose up -d
   docker compose logs -f roamkeep
   ```

`/data` 存放下载暂存文件、曲目状态和发现歌单 ID。同一份数据只运行一个后台实例。源码开发和本地测试见 [开发说明](DEVELOPMENT.md)。

### 验证部署

1. 首次刷新和扫描完成后，用配置 API Key 时的账号打开 Navidrome，确认「RoamKeep·Discovery」歌单里有可以播放的曲目。若本轮没有匹配到可用音频，先查看 RoamKeep 日志。
2. 从歌单中选一首尚未收藏和归档的曲目，点击曲目右侧的收藏按钮。等待 RoamKeep 完成归档和 Navidrome 扫描，再到正式库确认曲目已经入库。

## 日常使用

- **发现**。启动时立即读取推荐，随后每 6 小时刷新一次，默认不限每轮新增数量。RoamKeep 按录音 MBID 去重复用曲目。Navidrome 扫描成功后，曲目会进入「RoamKeep·Discovery」。本轮没有可播放结果时，保留现有歌单。
- **试听**。默认使用 go-music-api 的聚合搜索。指定 `GO_MUSIC_SOURCES` 时，按列表顺序查询。曲名允许模糊匹配，歌手名规范化后必须一致。专辑和推荐时长只参与排序，结果可能是现场版或混音版。优先选用通过校验的完整 FLAC，其他可用的完整版本也可入库。
- **收藏**。有待收藏的缓存曲目时，RoamKeep 默认每 15 秒检查一次。收藏后移入正式库，经扫描确认曲目 ID、目标路径和播放次数。音频或歌词重名时保留原文件，并跳过该曲目的归档。移库确认失败且已回滚时，可手动执行 `archive` 重新处理仍在收藏的曲目。
- **清理**。缓存默认保留 7 天，每小时检查一次。已收藏、正在播放或仍在当前发现歌单里的曲目会跳过。符合条件的音频和配套歌词会直接删除。个人歌单里的曲目需要收藏才会受到保护。

### 手动操作

```sh
docker compose exec roamkeep python -m roamkeep refresh
docker compose exec roamkeep python -m roamkeep archive
docker compose exec roamkeep python -m roamkeep cleanup --dry-run
```

`cleanup --dry-run` 会列出待清理曲目的录音 ID、艺人、歌名和路径。客户端找不到推荐歌曲时，先确认 Navidrome 已扫描发现目录，并且当前账号有权限查看该库。

## 可选配置

在 `compose.yaml` 的 `roamkeep.environment` 中，只填写需要覆盖的值。本机运行时通过项目根目录的 `.env` 配置。

| 变量 | 默认值 | 用途 |
|---|---|---|
| `PLAYLIST_NAME` | `RoamKeep·Discovery` | 发现歌单名称，改名时保留已有歌单 ID。 |
| `ARCHIVE_FILE_PATH_TEMPLATE` | `{album_artist} - {album}/{title}` | 相对于正式库的归档路径。 |
| `GO_MUSIC_SOURCES` | 聚合搜索 | 用逗号分隔的平台清单，按填写顺序搜索。 |
| `REFRESH_MINUTES` | `360` | 推荐刷新间隔，单位为分钟。 |
| `DISCOVERY_LIMIT` | `0` | 每轮最多新增的曲目数，`0` 表示不限。 |
| `ARCHIVE_SECONDS` | `15` | 收藏轮询间隔，单位为秒。 |
| `DISCOVERY_RETENTION_DAYS` | `7` | 缓存保留天数，`0` 关闭定期清理。 |

通常直接沿用容器内的 `/discovery`、`/library` 和 `/data`，只修改宿主机挂载。需要改容器内路径时，可分别覆盖 `DISCOVERY_DIR`、`LIBRARY_DIR` 和 `DATA_DIR`。Navidrome 报告的路径与 RoamKeep 的路径不同时，用 `NAVIDROME_DISCOVERY_DIR` 和 `NAVIDROME_LIBRARY_DIR` 指定映射。只有更换 ListenBrainz 服务时才需要设置 `LISTENBRAINZ_URL`。

使用独立音源服务时，设置 `GO_MUSIC_API_URL`，并移除示例中的 go-music-api 服务及对应的 `depends_on`。将此变量显式设为空字符串会关闭下载。只运行归档和清理时，可留空 `LISTENBRAINZ_USER`。

### 归档路径模板

模板使用 `{字段名}`，以 `/` 划分目录。路径相对于正式库，扩展名由程序添加。模板中的字段不能使用格式说明，例如 `{track:02}`。

| 字段 | 内容 |
|---|---|
| `{album_artist}` | 专辑艺人，缺失时使用歌曲艺人。 |
| `{artist}` | 歌曲艺人标签或推荐信息。 |
| `{album}` | 专辑标签或 Navidrome 报告的专辑名。 |
| `{title}` | 曲名标签或推荐信息。 |
| `{track}`、`{disc}` | 两位曲序和碟序，缺失时为空。 |
| `{track_prefix}` | 如 `03 - ` 或 `02-03 - `。缺少曲序时为空。 |

缺少名称时使用 `Unknown Artist`、`Unknown Album` 或 `Unknown Track`。想加入曲序时，可以用 `{album_artist} - {album}/{track_prefix}{title}`，这样缺少曲序的文件也能正常命名。

归档时优先使用音频原有标签。文件有 MusicBrainz 录音 ID 和专辑名时，可用能够确认的官方发行版信息补足路径字段。查询结果只用于路径，修改模板只影响后续归档的文件。
