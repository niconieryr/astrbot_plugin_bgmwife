# 二次元老婆 · Bangumi

AstrBot 群聊插件。每天抽取一位女角色，支持换老婆、牛老婆、复仇、交换、个人与群图鉴、排行榜和四套卡片模板。

本项目由 niconieryr 基于 monbed 的 [astrbot_plugin_animewifex 2.5.2](https://github.com/monbed/astrbot_plugin_animewifex/tree/ecae5d9b3424ac9e9c95085b14f9598726515bd7) 修改，保留原作者署名与 [AGPL-3.0 许可证](LICENSE.txt)。上游源于 [zgojin/astrbot_plugin_AW](https://github.com/zgojin/astrbot_plugin_AW)。主要改动见 [更新日志](CHANGELOG.md)。网络用户可从[本仓库](https://github.com/niconieryr/astrbot_plugin_bgmwife)获取对应源码。

## 安装

在 AstrBot 4.30.5 或更高版本的插件页用仓库链接安装，仓库地址为 `https://github.com/niconieryr/astrbot_plugin_bgmwife`。本版使用独立插件 ID 和数据目录，启用前请停用指令相同的其他版本。已在 AstrBot 4.30.5 和 Python 3.12 验证加载与重载。适用于 OneBot v11 和上游支持的 QQ 官方机器人群聊。请按平台能力配置发送方式，卡片渲染需要 AstrBot 文转图服务，失败时可回退文字。

安装包不附带图库。可在「插件详情 → 老婆面板」开启每周同步来建立全站角色库，也可以按作品导入角色。

## 抽取和图鉴

每位已核实的女角色在抽取池中占一个名额，尚无图片的角色也计入个人和群图鉴的总数。先等概率抽角色，再随机选择该角色的一张本地图。图片数量不影响角色概率。当天重复查询沿用原结果，换老婆排除当前角色。图鉴按稳定角色 ID 记录解锁，导入不会自动授予收藏。

有本地图时直接使用，管理员上传和旧图库优先于 Bangumi 缓存。首次抽到缺图角色时才请求 Bangumi 角色资料和图片，图片校验成功后保存到插件数据目录，重载后继续使用。同一角色的并发请求共用一次下载。翻看图鉴、浏览角色库和导入作品都不会预取图片。

图片等待超过 7 秒时先回复文字，后台下载可继续。下载异常后 5 分钟内不重复请求，条目暂无图片时等待 24 小时。冷却时间在内存中，期满后再次抽到或查询该角色时重试。缺图和网络故障不影响当天分配与解锁记录。

## 同步 Bangumi 全站女角色

### 每周自动同步

在「老婆面板 → 设置 → Bangumi」开启「每周自动同步 Bangumi 全站女角色」并保存。新安装默认关闭。首次启用会检查[官方归档清单](https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json)，此后每周三北京时间 08:00 检查一次。停机错过检查时会在下次启动补查。可在「角色库」点击「刷新」查看结果和下次检查时间。

归档的 SHA-256 与本地相同时，仅查询清单。发现更新后，插件通过配置的 Bangumi 代理或直连下载 ZIP，校验文件大小与 SHA-256，再由独立 Python 进程合并角色资料。请为临时归档、数据库和事务留出足够磁盘空间，每次下载约数百 MB。合并成功后自动刷新抽取池和图鉴，无需重载。下载、校验或导入失败时保留原数据，6 小时内重试。检查时间保存在插件数据目录的 `weekly.json` 中。

自动同步与手动导入都按 Bangumi ID 合并，保留本地图片和已解锁记录，不自动删除已有条目，也不会预先下载角色图。需要提前收录新角色时仍可按作品导入。

### 手动导入归档

从 [Bangumi 官方归档](https://github.com/bangumi/Archive) 的[最新文件信息](https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json)读取 `browser_download_url` 和 `digest`。下载 ZIP，保留原文件名。先备份数据并暂停插件写入，再用安装好依赖的 Python 3.12 运行以下命令。将示例路径和校验值替换为实际值，第二个参数指向本插件的数据目录。

```sh
python sync_archive.py /example/dump-YYYY-MM-DD.HHMMSSZ.zip /example/plugin_data/astrbot_plugin_bgmwife --sha256 "sha256:<digest>"
```

工具先核对 SHA-256，再读取角色表中性别明确为女性的条目，包括未关联作品的角色。按 Bangumi 角色 ID 合并，保留原角色键、显示名称、本地图、人工确认的角色及历史记录。性别不明或有歧义的条目不会自动加入。工具只写入角色资料与作品关联，事务完成后输出归档人数、新增人数和可抽取总数。重载插件后，在「角色库」查看归档日期和人数。

## 老婆面板

1. 打开「作品导入」，输入 Bangumi 作品 ID 或作品链接，预览标题并确认。插件用 [Bangumi API](https://github.com/bangumi/api) 逐个查询角色，不限制戏份。仅将明确标注为女性的角色加入抽取池和图鉴。已有角色按 Bangumi 角色 ID 关联多部作品，优先保留已有本地图片。
2. 导入进度显示已处理人数、尚未缓存和导入失败的角色编号。可重复导入同一部作品以重试失败项。一次处理一部作品，进度只在当前进程保留，重载会中断任务，已写入条目保留。任务完成后刷新抽取池。
3. 在「角色库」搜索角色、别名、作品或编号，点击「查看资料」追加图片。一次上传一张，单张上限 20 MiB。本地图优先。
4. 迁移后可在「待核实」中检查原图、输入 Bangumi 角色编号或角色链接。外部角色必须确认为女性。留空仅适用于管理员已核实的本地女角色。已排除、待核实的条目不计入图鉴。合并前请确认图片与目标角色一致。

## 指令与配置

| 指令 | 用途 |
| --- | --- |
| 老婆帮助、抽老婆、查老婆 @群友、群老婆 | 帮助和今日角色 |
| 老婆图鉴、群老婆图鉴、老婆排行 | 查看收藏和排行，图鉴可带页码 |
| 牛老婆 @群友、复仇、换老婆、重置牛、重置换 | 争夺、更换和次数管理 |
| 交换老婆 @群友、同意交换、拒绝交换、查看交换请求 | 群内交换 |
| 切换NTR开关状态、清理图鉴 | 管理员操作，清理前会预览 |

「每天换老婆最大次数」填 `-1` 可不限次换老婆，填 `0` 禁止更换，正整数为每人每天的更换上限。先用「抽老婆」领取今日角色，再用「换老婆」重抽。不限次时仍记录当天已换次数，「重置换」不消耗机会也不会禁言。改回正整数后，当天已换次数照常计入限额。

可在插件配置调整管理员、触发前缀、每日次数、成功率、禁言时长、模板和回复文案。重置失败可能触发禁言，需机器人有群管理权限，设为 0 可关闭禁言。协议端无法读取本机路径时，卡片发送方式选 Base64。可选的 `bangumi_proxy` 为 HTTP 代理地址，留空直连。查询 Bangumi 资料和首次获取缺少的角色图需要外网，不上传本地图片或群记录。

请限制 WebUI 管理权限。面板能修改配置、审核角色和删除群数据。角色库、图片、群记录与图鉴位于 AstrBot 数据目录的 `plugin_data/astrbot_plugin_bgmwife/`。备份时应在停止写入后一起保存此目录和 `config/astrbot_plugin_bgmwife_config.json`。请使用有权使用的图片与资料，仓库不附带图库或运行数据。

## 离线导入旧图库

先备份旧数据。在安装好依赖的环境中，用 [官方 Archive](https://github.com/bangumi/Archive) 的数据包建立候选集。图库支持子目录、同名不同图及 `作品!角色_2.jpg` 这样的编号。工具要求目标目录不存在，旧目录保持原样。

```sh
python archive_match.py /example/images /example/dump.zip /example/cache.json
python import_gallery.py /example/images /example/cache.json /example/new_data --groups /example/legacy/config
```

按作品和名字或别名进行匹配，多个同分候选留待人工确认。可选参数 `--groups` 读取兼容旧版的数字群号文件，用有证据的最后一次分配记录初始化个人图鉴，保留兼容的次数项。未知角色不会自动写入历史图鉴，审核后也不会追溯授予。请核对导入报告，停用插件后再将新数据目录放到对应位置。已有数据目录不要直接覆盖。

## 开发

在隔离环境安装 `requirements.txt`，于仓库根目录执行 `python -m unittest discover -s tests` 和 `node --check views/panel/app.js`。测试使用模拟事件和本地样例。
