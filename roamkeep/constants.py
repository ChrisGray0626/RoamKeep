"""用户配置的默认值和状态路径前缀。"""

# 本机运行时相对于项目目录。镜像在 Dockerfile 中使用容器内的挂载路径。
DEFAULT_DISCOVERY_DIR = ".dev/discovery"
DEFAULT_LIBRARY_DIR = ".dev/library"
DEFAULT_DATA_DIR = ".dev/roamkeep"
DEFAULT_NAVIDROME_DISCOVERY_DIR = "/discovery"
DEFAULT_NAVIDROME_LIBRARY_DIR = "/library"
DEFAULT_LISTENBRAINZ_URL = "https://api.listenbrainz.org"

# 用户可通过 PLAYLIST_NAME 和 ARCHIVE_FILE_PATH_TEMPLATE 自定义。
DEFAULT_PLAYLIST_NAME = "RoamKeep·Discovery"
DEFAULT_ARCHIVE_PATH_TEMPLATE = "{album_artist} - {album}/{title}"

# DISCOVERY_LIMIT：每轮最多新增的曲目数，0 表示不限。
DEFAULT_DISCOVERY_LIMIT = 0
# DISCOVERY_RETENTION_DAYS：未受保护的发现曲目保留天数，0 关闭定期清理。
DEFAULT_DISCOVERY_RETENTION_DAYS = 7
# ARCHIVE_SECONDS：查询 Navidrome 收藏状态的间隔，单位为秒。
DEFAULT_ARCHIVE_INTERVAL_SECONDS = 15
# REFRESH_MINUTES：重新读取 ListenBrainz 推荐的间隔，单位为分钟。
DEFAULT_REFRESH_INTERVAL_MINUTES = 360

# SQLite 中的逻辑路径前缀，与实际挂载目录无关。
DISCOVERY_STATE_PREFIX = "Discovery"
LIBRARY_STATE_PREFIX = "Library"
