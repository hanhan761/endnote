# endnote

> **统一技能入口：[yun（计算 · 提醒 · Google Drive 归档）](https://github.com/hanhan761/yun)。**
> endnote 服务源码已保留历史地合入该仓库的 `components/endnote`；本仓库继续保留独立服务与原有 API。
> 新技能安装与云盘“不走梯子、失败不回退”的传输入口请使用 yun；Google 网络可达性和用户授权仍需单独验证。

![endnote 功能概览](docs/images/endnote-overview.png)

**end 的时候 note 一下。** 为实验和后台任务提供条件触发的邮件提醒。

[打开网页直接使用](https://am.matterswarm.com/endnote/)：填收件邮箱、选择条件、创建提醒，下载脚本后运行：

~~~bash
python endnote-task.py -- python train.py
~~~

无需验证码，也无需手动申请密钥。脚本自动配置当前任务的访问凭据；请保管好下载的脚本，不要公开上传。创建后立即开始监控，请及时启动实验。

## 最新通用功能

- 任务进度条：使用显式百分比或同范围已完成/总量指标；没有可靠进度就保持未知。
- 多机本地磁盘汇总，以及可选的[手动超算快照](docs/HPC.md)，不公开任何机器账户或连接配置。
- [实验事件控制台与只读 MCP 工具](docs/CONTROL.md)：显式登记、事件去重、有界脱敏日志和事件订阅。
- [可选 OAuth](docs/OAUTH.md)：限定实验与权限的授权、令牌续期和撤销。
- 本地技能支持经明确授权的检查点巡检与有限续跑；服务端 MCP 不执行恢复命令。

这些能力的代码与合成测试已包含在仓库中；本地测试不代表已连接外部客户端或部署到任何机器。

## 什么时候提醒

| 条件 | 行为 |
| --- | --- |
| 开始 | 创建任务、开始监控时提醒，附私有任务看板链接（可关闭） |
| 成功 | 实验正常结束后提醒 |
| 失败 | 实验报错或命令非零退出后提醒 |
| 失联 | 超过指定时间没有收到心跳时提醒，默认 5 分钟 |
| 运行超时 | 达到你选择的运行时长时提醒 |
| 指标阈值 | 代码上报的指标满足规则时提醒 |

条件可以选择。正常心跳只上报状态，**不会每隔一分钟发邮件**。首次创建提醒会发送一封测试邮件，后续创建不重复发送绑定测试。

## 一封开始邮件，一个全部任务看板

默认创建任务时发送 [开始] 邮件。这表示监控开始，实验需要你及时启动或接入，不代表服务替你执行了命令。网页可取消“开始监控”提醒，SDK 或 HTTP 可设置 notify_start=false。

邮件内“查看这个邮箱的全部任务进展”链接打开私有状态看板，无需登录或输入验证码。不同电脑、浏览器和账号创建的任务，只要收件邮箱相同，就会汇总展示。

- 紧凑状态表格和跨页筛选计数；全局名称或编号搜索、状态筛选，每页最多 200 个任务。当前页按任务名称的项目前缀聚类，组内按创建时间排列；同项目连续显示，以浅色背景区分，不增加分组标题；自动更新不会因状态变化重新排序。
- 最后心跳、失联提示、创建时间、运行时长及最新通知状态；每 5 秒自动刷新。
- 任务进度列按已上报的显式百分比或完成/总量显示；没有可靠数据时不猜测。点击实验名称打开详情，按需查看重点指标趋势（优先规则指标，其次 loss，否则首个指标）；每 30 秒至多一个采样点，每任务保留最近 120 点，图中展示最近 60 点。
- 已成功、失败、取消以及心跳失联的任务可一键归档，从默认总览和统计中移除；在“已归档”中可以恢复。归档按邮箱同步，不需要每台浏览器重新整理；只调整显示，不停止实验或邮件提醒。

链接只通过邮件提供，单任务凭据不能获取它；持有链接者可查看该邮箱任务、整理已结束或心跳失联任务的归档视图，以及接入或停用机器遥测，不能执行或终止实验，请勿公开转发。所有新邮件都附看板链接和原有的一键屏蔽链接。

看板读取使用 SQLite 并发只读快照，大响应支持 gzip 压缩；发信在后台进行，新通知会唤醒空闲发信线程。看板每 5 秒自动更新，回到页面或网络恢复时立即更新，不需要手动刷新；邮件到达时间受队列、限额和邮件服务影响。

开始和首次接入测试邮件均计入发送限额，达到限额时可能排队。已结束任务保留 30 天。旧任务的历史指标不会补造，升级后新上报的指标才开始采样。

## 排队与运行状态

等待资源或前置任务时，上报 queued；真正开始执行时上报 started。排队期间正常上报 heartbeat，看板会持续显示“排队中”，直到收到 started；失联、成功或失败状态优先显示。创建后尚未首次上报的任务显示“待启动”，旧任务不会被猜测为排队。queued/started 只更新状态，不重复发送开始邮件。

SDK 中可调用 run.queued() 和 run.started()；HTTP 事件示例：

~~~json
{"event_id":"queue-001","type":"queued"}
{"event_id":"start-001","type":"started"}
~~~

内部状态标记 endnote_queued 由服务维护，请勿将它用作实验指标。底层兼容接口的 status 保持 running，看板按排队标记区分执行状态。

## 可选的多机器仪表盘

顶部显示机器资源卡片，替代原任务统计块；实验状态计数仍保留在筛选标签中。布局参考 [Beszel](https://github.com/henrygd/beszel) 和 [Glances](https://github.com/nicolargo/glances) 的紧凑监控方式，使用 endnote 原有风格。

在私有看板点击“接入机器”，填写名称，下载采集脚本，然后在目标机器运行：

~~~bash
python endnote-machine.py
~~~

Python 3.10+，标准库，无需另外安装 Python 依赖。可选接入 Linux 或 Windows，每个邮箱最多 12 台机器，每台最多展示 8 块 NVIDIA GPU。多台机器自动网格排列，窄屏改为单列。展示 CPU 使用率和温度、GPU 使用率和温度、显存、功耗、内存及已挂载本地磁盘的汇总容量（按文件系统去重，排除内存盘、网络盘和 Snap 镜像盘；Windows 统计固定磁盘）；没有 NVIDIA 驱动或可读温度传感器时，相应指标显示“暂无数据”。当前 CPU 温度采集支持 Linux 的可读 CPU 传感器，Windows CPU 温度留空。

目标每 1 秒采集并上报，机器卡片每 1 秒请求最新数据；实验列表仍每 5 秒更新。请求耗时超过周期时不重叠或补发追赶，网络故障时自动退避。90 秒没有上报会显示“离线 · 数据已过期”；历史值会变淡。只保存最新快照，不抓取日志、文件、进程命令、网络地址，不开放额外监听端口。机器只主动提交资源数值，服务不会连接任意机器地址或执行命令。此功能不会额外发送资源报警邮件。

采集脚本包含该机器专用凭据，请私下保存、勿提交 Git。凭据只能上报这一台机器，无法读取其他机器或执行实验。看板可停用、重新启用上报权限，关闭脚本也会停止采集。机器监控与实验提醒独立；不接入仍可正常使用实验提醒。

API：POST /v1/dashboard/{私有令牌}/machines 按名称创建；GET 同路径只返回该邮箱机器；POST /v1/dashboard/{私有令牌}/machines/{id} 接收 {"enabled":false/true}；POST /v1/machines/{id}/telemetry 使用该机器 Bearer 凭据上报。所有管理请求使用私有看板权限，不接受以邮箱猜测读取。

## 实验多了，怎么区分邮件

同一项目使用相同的首段名称，后接空格和模型、参数或轮次；看板会将这个项目前缀相同的记录放在一起。不要在项目前缀中插入空格。例如“图像分类 ResNet50 seed42 第3次”。默认标题：

~~~text
[成功] 图像分类 ResNet50 seed42 第3次 · #a1b2c3d4
[失败] 图像分类 ResNet50 seed99 第4次 · #e5f6a7b8
[中断] 图像分类 ResNet50 seed42 第3次 · #a1b2c3d4
~~~

标题里的“中断”表示超过阈值未收到心跳，不代表已经确认进程崩溃。正文写明失联阈值与最后心跳时间；超时写明运行时长上限，指标提醒写明命中的规则。

同名实验通过任务编号区分，正文包含完整任务 ID 和创建时间。本地技能会根据实际实验配置取名，复用时不用再逐项解释。已有任务采用旧默认模板时，也会自动使用新标题；自定义模板保留，可使用 $task_id 插入编号。

## 不想收到邮件怎么办

**每封邮件底部都有一键屏蔽链接。** 点击后，这个邮箱会加入全局黑名单：取消待发邮件、停止相关任务的提醒，任何人都不能再用接口向它发信。已交给邮件服务器的邮件无法撤回。

链接使用随机令牌，不在 URL 中暴露邮箱。请不要公开分享屏蔽链接。

## Python 命令行接入

Python 3.10+，只用标准库，无第三方运行依赖：

~~~bash
git clone https://github.com/hanhan761/endnote.git
cd endnote
python -m endnote.client run --email you@example.com --name "模型训练" -- python train.py
~~~

可将 email 保存到自己用户目录的 ~/.config/endnote/preferences.json，后续省略 --email；技能会复用已授权的默认邮箱，不重复询问。不要提交真实邮箱或私有配置到 Git。

实验命令在调用客户端的机器上执行；服务只接收事件，不执行你提交的命令。

## Python 指标提醒

~~~python
from endnote.client import Client

with Client().experiment(
    "模型训练",
    email="you@example.com",
    heartbeat_timeout=300,
    runtime_timeout=7200,
    rules=[{"metric": "loss", "op": "lt", "value": 0.01}],
) as run:
    # 在真实训练循环中主动上报指标
    run.metric(loss=0.005)
~~~

正常退出报告成功，异常退出报告失败。指标需要代码主动上报，客户端不解析日志。规则支持 gt、gte、lt、lte、eq；每条规则命中后提醒一次。自动心跳证明上报进程活着；要检测训练卡住，需要在实际关键步骤上报进展。

## HTTP API

基地址：https://am.matterswarm.com/endnote

直接创建：POST /v1/quick/tasks，无需鉴权，Content-Type: application/json：

~~~json
{
  "email": "you@example.com",
  "name": "模型训练",
  "notify_start": true,
  "notify_on": ["succeeded", "failed", "heartbeat_timeout"],
  "heartbeat_timeout": 300,
  "runtime_timeout": null,
  "rules": []
}
~~~

返回 id、task_key、status。客户端自动保存 task_key；自写 HTTP 客户端需要私下保存它，并在当前任务的请求中发送 Authorization: Bearer TASK_KEY。

| 方法与路径 | 用途 |
| --- | --- |
| POST /v1/quick/tasks | 按邮箱直接创建提醒，无需验证 |
| POST /v1/tasks/{id}/events | 上报当前任务事件 |
| GET /v1/tasks/{id} | 查看当前任务条件、状态、通知 |
| DELETE /v1/tasks/{id} | 删除当前任务及待发通知 |
| GET /health | 查看服务健康状态 |

事件示例：

~~~json
{"event_id":"heartbeat-001","type":"heartbeat"}
{"event_id":"epoch-001","type":"metric","metrics":{"loss":0.005}}
{"event_id":"finished-001","type":"succeeded"}
~~~

失败用 failed，取消用 cancelled。不同事件使用不同 event_id，重试沿用原 ID。结束后不能恢复运行，重跑需要新任务。不同任务访问凭据隔离，即使邮箱相同也不能访问其他任务。

heartbeat_timeout 为 30–86400 秒，runtime_timeout 为 30–2592000 秒或 null。notify_on 支持 succeeded、failed、heartbeat_timeout、runtime_timeout；指标规则独立设置。公开任务名称仅允许文字、数字、空格、括号和连字符，最多 60 字符；指标名称使用字母、数字和下划线，不以数字开头。

HTTP 400 表示参数不正确，401/403 表示凭据无效、邮箱已屏蔽或网页来源不允许，404 表示任务不可访问，409 表示已结束，429 表示达到限额。请求体最多 16 KiB，不开放跨域浏览器调用。

已有账号的 /v1/tasks、账号管理接口仍保留兼容；直接使用流程不需要它们。

## 限制、隐私与资源

公开直接使用：每邮箱每天最多创建 3 个任务、尝试发送 3 封邮件，每 IP 每小时最多创建 3 个任务；首次测试和失败重试也计入发送次数。使用固定邮件模板，不接受任意邮件正文或发件人。全站还有创建、发信和队列上限。

心跳正常时不发邮件。成功、失败和运行超时各提醒一次；失联恢复后可重新布防，两次失联提醒至少间隔 15 分钟。已结束的任务和通知保留 30 天。不要在任务名称和指标中提交秘密或敏感数据。

通知状态 pending 表示待发，sent 表示 SMTP 已接受，dead 表示重试耗尽，blocked 表示被屏蔽。sent 不保证进入收件箱，请检查垃圾邮件。达到发送限额时可能延后。

服务使用 Python 标准库和 SQLite，不使用 GPU，不为每个任务启动独立进程。endnote 负责提醒，不负责恢复实验；服务本身或网络故障时，通知可能延迟。同一机器同时运行实验与提醒服务时，整机掉线需要独立外部监控。

## Codex 技能与自行部署

将 [skills/endnote](skills/endnote) 复制到 ~/.codex/skills/endnote，使用 $endnote 接入提醒。已授权的本机邮箱自动复用。

自行托管请看 [部署文档](deploy/README.md)。开发检查：

~~~bash
python -m pip install -r requirements.txt
python scripts/package_release.py
python -m unittest discover -s tests -v
node --test tests/dashboard_ui.cjs
~~~

[MIT 许可证](LICENSE)。
