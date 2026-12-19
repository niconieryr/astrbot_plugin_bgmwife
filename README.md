# 二次元老婆 · Bangumi

AstrBot 群聊插件。每天抽取一位女角色，支持换老婆、牛老婆、复仇、交换、个人与群图鉴、排行榜和四套卡片模板。

本项目由 niconieryr 基于 monbed 的 [astrbot_plugin_animewifex 2.5.2](https://github.com/monbed/astrbot_plugin_animewifex/tree/ecae5d9b3424ac9e9c95085b14f9598726515bd7) 修改，保留原作者署名与 [AGPL-3.0 许可证](LICENSE.txt)。上游源于 [zgojin/astrbot_plugin_AW](https://github.com/zgojin/astrbot_plugin_AW)。主要改动见 [更新日志](CHANGELOG.md)。网络用户可从[本仓库](https://github.com/niconieryr/astrbot_plugin_bgmwife)获取对应源码。

## 安装

在 AstrBot 4.30.5 或更高版本的插件页用仓库链接安装，仓库地址为 `https://github.com/niconieryr/astrbot_plugin_bgmwife`。本版使用独立插件 ID 和数据目录，启用前请停用指令相同的其他版本。已在 AstrBot 4.30.5 和 Python 3.12 验证加载与重载。适用于 OneBot v11 和上游支持的 QQ 官方机器人群聊。请按平台能力配置发送方式，卡片渲染需要 AstrBot 文转图服务，失败时可回退文字。

首次安装没有附带图库。进入「插件详情 → 老婆面板」添加角色。

1. 打开「作品导入」，输入 Bangumi 作品 ID 或作品链接，预览标题并确认。插件用 [Bangumi API](https://github.com/bangumi/api) 逐个查询角色，不限制戏份。仅将明确标注为女性的角色加入抽取池和图鉴。已有角色按 Bangumi 角色 ID 关联多部作品，优先保留已有本地图片。没有图片时才尝试获取一张角色图。
2. 导入进度显示已处理人数、缺图和失败的角色编号。可重复导入同一部作品以重试失败项。一次处理一部作品，进度只在当前进程保留，重载会中断任务，已写入条目保留。任务完成后刷新抽取池。
3. 在「角色库」搜索角色、别名、作品或编号，点击「查看资料」追加图片。一次上传一张，单张上限 20 MiB。本地图优先，缺图角色仍参与抽取，回复仅含文字。
4. 迁移后可在「待核实」中检查原图、输入 Bangumi 角色编号或角色链接。外部角色必须确认为女性。留空仅适用于管理员已核实的本地女角色。已排除、待核实的条目不计入图鉴。合并前请确认图片与目标角色一致。

抽取先在所有可用角色中等概率选择一位，再随机选择该角色的一张本地图。图片数量不影响角色概率。当天重复查询沿用原图，换老婆排除当前角色。图鉴按稳定角色 ID 计数。日常抽取和查图鉴无需访问 Bangumi。

## 指令与配置

| 指令 | 用途 |
| --- | --- |
| 老婆帮助、抽老婆、查老婆 @群友、群老婆 | 帮助和今日角色 |
| 老婆图鉴、群老婆图鉴、老婆排行 | 查看收藏和排行，图鉴可带页码 |
| 牛老婆 @群友、复仇、换老婆、重置牛、重置换 | 争夺、更换和次数管理 |
| 交换老婆 @群友、同意交换、拒绝交换、查看交换请求 | 群内交换 |
| 切换NTR开关状态、清理图鉴 | 管理员操作，清理前会预览 |

可在插件配置调整管理员、触发前缀、每日次数、成功率、禁言时长、模板和回复文案。重置失败可能触发禁言，需机器人有群管理权限，设为 0 可关闭禁言。协议端无法读取本机路径时，卡片发送方式选 Base64。可选的 `bangumi_proxy` 为 HTTP 代理地址，留空直连。仅导入和核查资料需要外网，不上传本地图片或群记录。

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
