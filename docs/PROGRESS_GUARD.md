# 独立进度核验 v1

## 当前状态

2026-12-08 已在授权 4090 workstation 激活进度可信判定 v1。基于真实生产源码合并，保留原有 100 指标容量修复；离机构建，SHA256 校验后切换不可变 release，只重启 Endnote。旧 release 和数据库在线快照保留，入口／其他业务服务未变。

验证：245 项 Python 单测、37 项直接针对生产候选包的兼容测试、41 项前端测试、1400/768/390px 浏览器回归；发布后源站／公网 63 秒四轮检查通过。真实账号 148 条任务均返回 assessment。

本次用户明确授权临时容量例外，未修改全局资源限制。此授权不适用于未来发布；仍须检查实际可用空间、内存及 IO 压力。

**上线机制不等于旧任务已通过独立核验。** 旧记录保留原上报 status，未登记可信来源的 assessment 标为 unverified，不凭历史指标补百分比。下一阶段需按原任务证据逐批登记，完成影子观察；本版没有通用科学验收器，不自动授予删除权限。

## 接口与可信边界

- 原 /v1/tasks/{id}/events 不变，status 是原上报声明。新增独立 assessment，GET /v1/tasks/{id}/assessment 返回含最近 50 条审计的可信视图；任务详情、列表、MCP 及控制台也返回 assessment。
- 日常看板请求 display=1，以 display/display_summary 分开展示上报的运行、排队、失败、结束和失联；未登记不再覆盖这些分类。独立证据冲突或过期仍优先显示。assessment/assessment_summary 保持严格；verified=1 继续提供独立结论筛选。详见 DASHBOARD_PROGRESS.md。
- POST /v1/tasks/{id}/verification 仅接受独立、单任务验证凭据。任务和账号上报凭据均不能签发证明。不存在公开契约登记、任意代码或 URL 抓取接口。
- 可信运维在服务本地调用 ProgressGuard.enroll(task_id, contract)，将返回的 verification_key 直接存入独立凭据文件（0600），不能打印、提交或交给执行 Agent。契约和来源配置由可信运维控制，不能由被监控的生产者修改。
- 契约恰含 version=1、attempt、source_id、kind（experiment/archive）、unit、total、code_sha256、config_sha256、rules_sha256、freshness_seconds。后三个 SHA256 由原批准任务的代码、配置、验收规则实际计算；默认 freshness_seconds=180。分母和原验收规则不变，新尝试新 task。
- 验证帧绑定契约摘要、尝试、来源、单调 sequence 和原始 sampled_at；不能用重试发送时间刷新源证据。相同事件内容重试幂等，乱序、跨尝试和分母变化拒绝。运行态证据过期显示未知；终态证据保留历史事实。

## 只读采集与科学验收

运行 python -m scripts.progress_guard_observer PRIVATE_PROFILE --loop，由既有运维监督器管理唯一实例。私有 profile 指定 endpoint、credential_file、state_file、contract_sha256、attempt、source_id，以及 version_files/code/config/rules 所对应的固定文件（version_files 为三项字典）与 version_sha256（三项 SHA256，与登记契约一致）。每次采集先实际散列核对，版本变化停止核验。实验还指定 root、cases（每项为 execution 相对路径、numerical 相对路径和非空 predicate），可配固定 hq={binary,server,jobs}。来源须由可信控制器从原真实作业冻结，不接受上报 API 指定路径或命令。采集每 60 秒一次，采集失败不补证据、不重启实验；终态后停止。

数值回执谓词仅证明计算阶段，不证明科学验收。默认 accepted=0、acceptance=pending；只有已审查、锁定版本的项目独立验证程序重算验收项后，才能提交 passed。**本版尚未提供通用科学验收器，不会把所有退出零的任务自动变绿。** 合规阴性结果应按原协议验收，而非必须命中科学目标。

归档 profile kind=archive、manifest_file 指向运维核对后的固定清单：files 每项含 file_id/size/md5；catalog_file_id/catalog_md5 指向封存清单。采集器复用运维安装的既有 managed_drive_api.API；此客户端必须持续通过物理网卡直连检查，缺模块／直连失败即停止核验，不回退代理。逐文件重新查云端元数据和清单，不信任 upload-progress 或 completed 数字。本版始终不自动授予清理权限：cleanup_verified=false。恢复抽检和源文件占用仍须独立验证。

## 审计与通知

声明、登记和证明追加保存于 guard_audit，无 tasks 外键，不随 30 天任务清理级联删除；心跳不写作实验推进证据。独立证明有摘要和采集时间，可从查询命令追溯；这不是防管理员改库的外部公证系统。注册任务在独立核验通过前拦截成功通知，发送前再复核；旧任务成功邮件标明“自报未核验”。同一尝试的矛盾事件复用 incident 去重，计算正常结束后监控停止不再显示失联。

查询：python -m endnote.client assessment --task TASK_ID；yun：python scripts/yun.py notify assessment --task TASK_ID。未上线版本会返回 404，必须报告“服务尚未支持”，不能改为信任自报。

## 生产接入与验收

1. 保留现行 release 和数据库，确认容量、IO、端口及发布锁；核对候选改动与生产基线。仅在本地构建完整白名单制品，记录 SHA256，在 4090 校验后激活；数据库仅新增三张 guard 表，旧代码可忽略它们，回滚不能回滚数据库或覆盖新记录。
2. 对截图三项任务逐一核对原 HQ 作业和原始退出／比较回执，再绑定契约；预期历史数值回执 JAB 2/3、CT 2/3、Y 3/4，绝不以旧 37/114 或 1284/1284 作为科学验收。旧任务终态不改，独立凭证记录核验时刻及原收据年代。
3. 归档绑定原批次编号及稳定云端文件 ID，不能新上传一份制造验证成功。旧文件已按授权清理时，以云端和清理凭证核对，不因 staging 消失改判失败。
4. 影子采集后启用三项及归档门槛，观察 24 小时；无活跃任务时用隔离回放，不新启动科学任务。之后其余任务逐批登记，没有适配器的保持未核验。
5. 验证原站和公网健康、可信筛选、邮件门槛和回滚兼容性。未完成上述步骤不能宣布线上部署或全部任务已接入。

测试：python -m unittest discover -s tests -v；node --test tests/dashboard_ui.cjs；tests/dashboard_progress_browser.cjs 在生产同等 CSP 下验证 1400/768/390px、实际色条几何、刷新，以及伪造 succeeded+100% 无证据不显示条。所有邮件、作业及归档测试均使用隔离数据，不发送真实通知。
