# Deploy an immutable release

Deploy only to an explicitly authorized machine. Hostnames, recipient addresses,
SMTP settings, credentials, state and release receipts are private operator data.

## Build and test locally

~~~sh
python -m pip install -r requirements.txt
python scripts/package_release.py
python -m unittest discover -s tests -v
node --test tests/dashboard_ui.cjs
~~~

The builder vendors pinned OAuthlib and its license. Production performs no build
or dependency installation. Keep build artifacts out of Git.

## Activate on an authorized Linux host

The optional activate.py helper targets systemd, an existing cloudflared tunnel,
loopback port 8380 and the /endnote prefix. Review those assumptions before use;
it does not provision SSH, DNS or a tunnel. Pass the exact verified host identity:

~~~sh
sudo -n python3 deploy/activate.py /private/endnote-release.tar.gz ARCHIVE_SHA256 \
  --expected-hostname AUTHORIZED_HOST --public-hostname notify.example.com
~~~

Preinstall root-only /etc/endnote/smtp.json, or pass --smtp-env with an explicitly
approved local SMTP env file. Populated files never belong in Git. systemd
LoadCredential delivers the minimal SMTP configuration. TLS login and NOOP are
checked without sending a message.

Activation checks the archive SHA-256, bounded members, paths and file manifest;
takes deployment/tunnel locks; checks disk, memory, pressure and existing origins;
retains prior immutable releases and private rollback records. Disk reserve must
remain at least 2 GiB or 15%, whichever is greater. It switches /opt/endnote/current,
validates the service and ingress, and checks health. Observe origin/public health
for at least 60 seconds afterwards. No database or release cleanup is automatic.

Private paths: /opt/endnote/releases, /opt/endnote/ops, /var/lib/endnote and
/etc/endnote. Back up state privately and review schema compatibility before rollback:

~~~sh
sudo -n python3 deploy/activate.py --rollback /private/release.json \
  --expected-hostname AUTHORIZED_HOST --public-hostname notify.example.com
~~~

ENDNOTE_SIGNUP_ENABLED=false pauses registration. ENDNOTE_MAIL_ENABLED=false
pauses delivery while retaining pending mail. Optional OAuth setup is documented
in [OAUTH.md](../docs/OAUTH.md). Machine collectors are opt-in and downloaded
privately from the dashboard; no machine-specific installer is included.
