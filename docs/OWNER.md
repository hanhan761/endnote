# 使用所有者账户创建提醒

在已配置所有者凭据的机器上，读取当前用户私有的 `~/.config/endnote/credentials.json`，以其中的账户密钥访问 `POST /v1/tasks`。凭据文件由管理员配置，权限应限制为文件所有者可读写；不要将内容提交到仓库或写入日志。创建参数不需要邮箱，通知会发送到账户绑定的地址。

`POST /v1/quick/tasks` 是匿名入口，始终适用公开限额；填写已有账户的邮箱不会授予账户权限。如果调用客户端并提供了 `email` 参数，客户端会选择匿名入口。使用已保存的账户时省略该参数。

如果机器的系统代理不能连接网站，可以在客户端中针对该次 HTTPS 请求使用直连；不要关闭 TLS 证书校验。全局任务容量、接口速率、安全黑名单及邮件服务提供商自身的限制仍然有效。

任务完成或失败时上报相应事件；需要失联提醒时启用心跳超时并持续上报心跳。通知状态 `sent` 表示 SMTP 已接受，不等于收件箱已确认收到。

在已授权机器上使用项目 Python 客户端时，如果遇到代理握手错误，可仅在当前 Python 进程中加入直连例外，再使用已保存的凭据：

```python
import os
from endnote.client import Client

for name in ("no_proxy", "NO_PROXY"):
    os.environ[name] = ",".join(filter(None, [os.environ.get(name, ""), "am.matterswarm.com"]))

client = Client()
with client.experiment("实验名称") as experiment:
    # 在此处运行实验；心跳及完成或失败事件由客户端上报。
    pass
```

示例不传 `email`，因此使用已认证账户；真实实验应替换示例中的空操作。此设置只影响当前进程，不改变机器的全局代理。
