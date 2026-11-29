# 看板任务进度

“关键指标”列改为“任务进度”。保留每 5 秒刷新、搜索、分组、任务详情和归档行为；原始指标保留在单元格悬停提示与详情中。手机使用双行布局，下行显示进度条。

## 数据优先级

1. succeeded 显示 100%；其他终态不推定完成。
2. 显式百分比：优先 progress_percent / progress_pct / completion_percent / completion_pct / percent_complete / percent_completed（0–100）。
3. progress_ratio / completion_ratio 为 0–1；兼容 progress：0–1 为比例，大于 1 至 100 为百分比。新接入推荐 progress_percent 避免单位歧义。
4. 已完成 / 总量计数：优先现有汇总 main_archived / main_total、figures_published / figures_total、trials_reported / trials_planned，再识别 completed / total、step / total_steps、epoch / total_epochs 等通用字段；同前缀的 *_done / *_total 等可自动识别。只配对同一范围的计数，不把无关字段拼成比例。
5. 缺少可靠总量时不显示进度条和百分比，进度列用破折号表示缺失，状态由相邻状态列呈现；手机端不额外占据一行。

## 语义与边界

进度反映已上报指标的完成比例，不等同于科学收敛、验收通过或估计剩余时间；例如清单已处理比例不等于成功算例比例。失败 / 取消 / 失联保留最后已知进度并用状态色区分，失联不刷新进度。没有总量的持续监控任务保持未知且不显示条，既不根据运行时间猜进度，也不把资源利用率、loss 或候选数当百分比。数值非有限、负数、总数为零或完成数超总数均不作为比例。百分比小于 1% 显示 <1%，不足 100% 不显示四舍五入的 100%。

仅修改 dashboard.html / dashboard.css / dashboard.js，不修改 API、数据库、采集器、邮件、任务状态或实验进程。

## 2026-11-29 色条比例修复

色条使用 SVG rect 的 width 几何属性，而不是 style 属性；保持现有 style-src self 安全策略不变。浏览器回归测试直接加载生产 CSP，在桌面和平板/手机测量色条实际像素宽度与轨道之比，核对其等于上报百分比；同时验证 0%、100%、数据刷新及缺失进度不渲染条。此前内联样式方案在同一测试下被拒绝：71% 的实际填充为 100%。
