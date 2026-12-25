# Quick setup with Ansible

These steps turn a new server into a working production server: the backend with its API, admin and background tasks,
the five storefronts, nginx with TLS certificates, backups and everything around them. You need:

- A new server with Debian 13 from the hosting, and its root login.
- From the password manager: `inventory.yml`, `secrets.yml` and the password of `secrets.yml` (the vault password).
  Your ssh key must be in `inventory.yml`, because after the setup you log in as yourself, not as root.

Two things are outside the server, ask the hosting or the domain registrar:

- The database server must let the new server in: add the new server's address to its allowed addresses.
- The sites' DNS names must point at the new server. The setup gets TLS certificates only for names that already
  point at it. You can switch them later and run the setup again.

The steps:

1. On your computer, copy the two files to the server, with its address in place of `SERVER`:

   ```sh
   scp inventory.yml secrets.yml root@SERVER:
   ```

2. Log in to the server and get this repository:

   ```sh
   ssh root@SERVER
   apt update && apt install -y git
   git clone https://github.com/andreynovikov/django-shop.git
   ```

3. Run the setup. It asks for the vault password, then works for half an hour or so, printing each step:

   ```sh
   django-shop/deploy/ansible/setup-server.sh ~/inventory.yml ~/secrets.yml
   ```

   It ends with a `PLAY RECAP` line: the setup succeeded when it shows `failed=0`. Just before it, the
   `Summary` lists what still needs you, or says that nothing is left. If the setup stops with an error, fix what it
   names and run the same command again: it continues where it stopped.

4. Do what the summary lists. The usual items:

   - **Names that don't reach this server yet**: switch their DNS to the new server, wait until the change has spread
     (`getent hosts www.sewing-world.ru` on the server shows the new address), then run the setup again. root can't log
     in any more, so from now on log in as yourself and use sudo:

     ```sh
     ssh nikolays@SERVER
     sudo /root/django-shop/deploy/ansible/setup-server.sh
     ```

   - <a id="uploaded-files"></a>**Uploaded files**: product pictures and the files of the admin's file manager are
     not in git or the vault. With backups set up (`server_db_backup_deployments`), the setup puts them back from
     the latest media snapshot when a site's `media/` is empty, and the summary says that it does. It runs in the
     background and can take hours, as fast as the backup host sends. The backup host must let the new server in:
     add its address to `backup_host_rest_server_clients` and run the playbook for the backup host (see
     [ansible/README.md](ansible/README.md#new-backup-host)). Until then the restore retries every 5 minutes. Follow
     it with `journalctl -fu media_restore@www.sewing-world.ru`. While `/www/www.sewing-world.ru/.media-restore`
     is there, the restore isn't done, and the hourly backups don't save `media/`. A run of the setup starts an
     unfinished restore again, where it stopped.

     While the old server still runs, copying from it is faster and has the newest files. Stop the restore first,
     if it runs. `ssh -A` lets the new server use your key to log in to the old one, and the last command gives the
     files to the service, which manages them:

     ```sh
     ssh -A nikolays@SERVER
     sudo systemctl stop media_restore@www.sewing-world.ru && sudo rm -f /www/www.sewing-world.ru/.media-restore
     rsync -a nikolays@OLD_SERVER:/www/www.sewing-world.ru/media/ /www/www.sewing-world.ru/media/
     sudo chown -R sworld:www-data /www/www.sewing-world.ru/media
     ```

5. Delete the copies in your home directory: `rm ~/inventory.yml ~/secrets.yml`. The setup keeps its own in
   `/root/django-shop/deploy/ansible`.

Each user who logs in with a password also sets up OTP codes once, see
[Two factor authentication](#two-factor-authentication). Until then they log in with their ssh key.

[deploy/ansible/README.md](ansible/README.md) explains what the setup does, how the secrets are kept, and how to run
it from your own computer instead. The rest of this file describes the server it sets up, step by step, as a reference
and for setting up a server by hand.

# Server setup

The [Ansible playbook](ansible/site.yml) configures the production server and backup host. It installs packages,
creates users, and manages nginx, TLS certificates, service units, timers and log rotation. On a new server it also
clones the backend, writes the secrets of the [vault](ansible/README.md#secrets) and starts the storefronts. PostgreSQL
runs on a separate server. The manual steps below describe the resulting setup.

Historically server is run under latest Debian Stable.

The following packages are required:

```sh
apt install sudo
apt install exim4
apt install rsync
apt install python3
apt install postgresql-client
apt install nginx
apt install libnginx-mod-http-brotli-filter
apt install uwsgi
apt install uwsgi-plugin-python3
apt install memcached
apt install redis-server
apt install certbot
apt install git
apt install curl acl systemd-timesyncd util-linux-extra
```

The following packages are required for building python packages:

```sh
apt install build-essential
apt install python3-dev
apt install libmemcached-dev
apt install libpq-dev
apt install libjpeg-dev
apt install tidy
```

Python packages are installed with uv, which Debian does not package. Install the release that the role's
`server_uv_version` names, after checking the archive against `server_uv_sha256`:

```sh
VERSION=<server_uv_version>
curl -fsSLO "https://github.com/astral-sh/uv/releases/download/$VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
echo "<server_uv_sha256>  uv-x86_64-unknown-linux-gnu.tar.gz" | sha256sum -c -
sudo tar xzf uv-x86_64-unknown-linux-gnu.tar.gz -C /usr/local/bin --strip-components=1 --no-same-owner \
  uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
```

The following packages are optional:

```sh
apt install less
apt install emacs-nox
apt install bind9-dnsutils
apt install htop
apt install apache2-utils
```

Install Docker (<https://docs.docker.com/engine/install/debian/#install-using-the-repository>)

Create users in this particular order (to preserve uids):

```sh
adduser andrey
adduser nikolays
adduser egor
```

Add users `andrey` and `nikolays` to `adm` group, which reads the logs in `/var/log`, nginx's among them, and those of
the sites (see [Environment setup](#environment-setup)).
Add user `andrey` to `docker` group.
Add users `andrey` and `nikolays` to `sudo` and `www-data` groups.
Add user `egor` to `www-data` group.

Setup correct timezone:

```sh
timedatectl set-timezone Europe/Moscow
```

Enable time synchronization. Ansible writes `/etc/systemd/timesyncd.conf.d/ntp.conf`:

```ini
[Time]
NTP=ru.pool.ntp.org
```

then restart time service:

```sh
systemctl restart systemd-timesyncd
timedatectl set-ntp true
```

Reconfigure Exim for internet mode to be able to send mails:

```sh
dpkg-reconfigure exim4-config
```

Increase memcached limits in `/etc/memcached.conf` file:

```
-m 256
```

## Service user

uWSGI, Celery, backups and storefronts run as the system user `sworld`. It has no password, shell, home or sudo,
and the code of the sites is read-only for it:

```sh
adduser --system --group --home /nonexistent --no-create-home sworld
```

The services run with the group `sworld` as well, which alone can read the secrets. They are kept out of
`www-data`, because people share directories through that group, and some of them hold what the deploys run, such as
the `docker-compose.yaml` of a frontend. nginx reaches the uWSGI sockets through the group `www-data` of the socket
units, and reads the uploads and static files, which everyone may read. [Environment setup](#environment-setup) lists
the directories the user writes. Its logs hold customers' data, so they are kept from `www-data` too: only the group
`adm` reads them.

## ssh

Create `/etc/ssh/sshd_config.d/10-server.conf`. sshd keeps the first value it reads of each option, and the files
of `sshd_config.d` come first, in the order of their names. Cloud images have `50-cloud-init.conf` with
`PasswordAuthentication yes`, so this file must sort before it:

```
PermitRootLogin no
PasswordAuthentication no
X11Forwarding no
AllowUsers andrey nikolays egor deploy
ClientAliveInterval 60
ClientAliveCountMax 8
```

`PasswordAuthentication` covers only the `password` method of ssh, which cannot ask for an OTP code. Logins with a
password go through `keyboard-interactive`, which asks for the password and the OTP code, see
[Two factor authentication](#two-factor-authentication). Ansible builds `AllowUsers` from `server_users` and
`server_ssh_extra_users`, which includes the frontend deployment account `deploy` by default.

## Two factor authentication

Install required package:

```sh
apt install libpam-google-authenticator
```

Execute `google-authenticator -t -d -f -r 3 -R 30 -W` for every interactive user to generate OTP codes.

Add the following line to the bottom of the `/etc/pam.d/sshd`:

```
auth required pam_google_authenticator.so
```

Enable keyboard-interactive logins, formerly called challenge response, in `/etc/ssh/sshd_config.d/two_factor.conf`:

```
KbdInteractiveAuthentication yes
```

`journalctl -u ssh | grep Accepted` shows how users log in: `publickey`, or `keyboard-interactive/pam` for a
password with an OTP code.

## Firewall

Only ssh, HTTP, HTTPS and HTTP/3 are open, and the hosting's Zabbix servers may reach the agent. Everything else, such
as Prometheus and node-exporter, is reachable from the server itself only. The storefront containers on `docker0`
reach the API through nginx at the server's public address, and nothing else on the server. Skip this section where
the hosting's firewall allows the same and nothing else. `/etc/nftables.conf`:

```
#!/usr/sbin/nft -f
# Only the table "host" is replaced on reload. Docker keeps its own tables, which "flush ruleset" would delete.
table inet host
delete table inet host

table inet host {
    chain input {
        type filter hook input priority filter; policy drop;
        ct state established,related accept
        ct state invalid drop
        iif lo accept
        iifname "docker0" tcp dport { 80, 443 } accept
        meta l4proto { icmp, ipv6-icmp } accept
        udp dport { 68, 546 } accept
        tcp dport { 22, 80, 443 } accept
        udp dport { 443 } accept
        ip saddr { 92.53.116.12, 92.53.116.111, 92.53.116.119 } tcp dport 10050 accept
    }
}
```

Debian's `nftables.service` runs `nft flush ruleset` when it stops or restarts, which deletes Docker's rules too and
cuts the containers off the network. Make it remove only this table, in
`/etc/systemd/system/nftables.service.d/docker.conf`:

```ini
[Service]
ExecStop=
ExecStop=-/usr/sbin/nft delete table inet host
```

Keep an ssh session open, then:

```sh
systemctl daemon-reload
systemctl enable --now nftables
```

After changing the rules, apply them with `systemctl reload nftables`.

This firewall does not cover the ports Docker publishes. Docker forwards them to the container before the `input`
chain sees them, so a container published as `-p 9324:8080` is open to everyone. Publish on the loopback only, as
the frontends do: `127.0.0.1:9324:8080`.

# Nginx setup

The `nginx` tag installs the [bundled `nginx.conf`, site files and shared includes](ansible/roles/server/files/nginx/).
It creates `/var/cache/nginx`, enables the sites listed in `server_nginx_sites_enabled`, and removes Debian's
`sites-enabled/default` link in favor of the bundled `default.conf`. The dev site stays in `sites-available`.
The stats site, which serves Grafana and Prometheus, is enabled only with [Prometheus](#prometheus)
(`server_prometheus`).

The role enables a site once the TLS certificates its server blocks name are present, and gets the missing ones, see
[TLS certificates](#tls-certificates). It installs `/etc/nginx/htpasswd` from the [vault](ansible/README.md#secrets)
with owner `www-data`, group `root` and mode `0400`, so that only nginx's workers read it; the bundled `basic_auth`
include uses that file. By hand, put the certificates and the password file in place before enabling the sites. Keep
the TLS files and password hashes outside git.

From `deploy/ansible`, preview the nginx changes and then apply them together with log rotation:

```sh
ansible-playbook -i inventory.yml site.yml --limit server.example.ru -K --tags nginx --check --diff
ansible-playbook -i inventory.yml site.yml --limit server.example.ru -K --tags nginx,logrotate
```

Use the production host from your inventory in place of `server.example.ru`. During apply, Ansible runs `nginx -t`
with the installed files before reloading nginx. Changed nginx files get timestamped backups. Review the
[nginx runbook](ansible/README.md#nginx-sites) for first-run and recovery steps.

Site logs live under `/var/log/nginx`, with filenames based on the site:

```nginx
access_log   /var/log/nginx/www.sewing-world.ru_access.log upstream buffer=64k flush=5s;
access_log   /var/log/nginx/www.sewing-world.ru_4xx.log errored if=$notfound;
access_log   /var/log/nginx/www.sewing-world.ru_5xx.log errored if=$errored;
error_log    /var/log/nginx/www.sewing-world.ru_error.log;
```

nginx opens its logs as root, and on reopen gives them to `www-data`. Whoever can write the directory of a log can
replace the log with a symbolic link, and nginx then writes to the file it points to as root (CVE-2016-1247). Only
root can write `/var/log/nginx`, while `/www/<site>/logs` belongs to the [service user](#service-user). Debian's
`/etc/logrotate.d/nginx` rotates `/var/log/nginx/*.log` and keeps 14 days. Of the people, only the group `adm` reads
the files: they belong to `www-data:adm` with mode `0640`, as logrotate creates them. `nginx -t` creates the log of
a new site as `root:root` with mode `0644`, and a rotated log keeps its mode, so after `nginx -t` and before the
reload or restart the role gives every file in `/var/log/nginx` to `www-data:adm` and takes other users' access
away. The admin site logs its requests without query strings, and the referer without its query, in the
`upstream_noargs` format: the staff's searches hold customers' names and phone numbers. Its static files and media
go unlogged. The integrations' callbacks under `/integrations/`, whose query strings carry tokens, are logged without
query strings too, as is the outage page, where they end up while the backend is down. nginx's errors, such as a
backend that fails or times out, quote the whole request line, so the admin's uWSGI location and the callbacks log only
alerts in their error logs: the access logs keep the failures' statuses, and uWSGI's own logs their causes.
The legacy redirect log uses a `.jsonl` extension and has a [separate rotation rule](#log-rotation).

The bundled `nginx.conf` sets the worker limits, shared TLS session cache, upstream log formats, gzip and Brotli
compression, and the `next_image` cache. If configuring a server manually, install `libnginx-mod-http-brotli-filter`
and create `/var/cache/nginx` before checking the configuration with `nginx -t`.

## Storefront outage pages

Each storefront deployment, including stage, provides `unavailable.html` in its own `.docker/public/` directory.
nginx serves it internally for 502, 503 and 504 responses from the storefront proxy. Clients receive HTTP 503
with `Retry-After: 120` and `Cache-Control: no-store`. If the file is missing, nginx still returns 503. Keep the
page self-contained so it can render while the container is down. Next.js handles storefront 404 responses.

The storefront's own proxy of the API, `/api/`, is left out (`sw_proxy_base` without `sw_proxy_params`): its replies
reach the browser as the API and Next.js give them, errors too, so that a refused payment's 502 keeps its message.
Only nginx's own errors there, while Next.js doesn't answer, are nginx's pages, which the storefronts read as "the
site is unavailable".

## Media files

Content admins upload the files that HTML text links to (images, videos, documents) in the admin's file manager,
"Швейный Мир › Файлы" ([django-admin-filemanager](https://github.com/andreynovikov/django-admin-filemanager)), and not over FTP. The files go into the site's `media/`, which the
[service user](#service-user) writes, so FTP can be turned off once nobody uses it.

- Product images are uploaded in the product admin only, and `products/` is read-only in the file manager
  (`FILEMANAGER_PROTECTED`). `manage.py cleanup_product_images` links files named after products to the products
  that lack such images and lists the files nothing links to; `--apply` makes the changes and deletes those files,
  which only the daily media snapshots keep (see [Database backups](#database-backups)). The singer storefront's
  home page links to four product images by path.
- The bundled admin site sets `client_max_body_size 10M`. For larger uploads, adjust the limit in its site file
  and apply the `nginx` tag.
- The main and API sites set `expires 14d` on `/media/`. The API's media URLs end in `?v=<hash of the file>`, so a
  replaced file gets a new URL there; links to a file in HTML text don't, and clients can keep using a cached copy
  of a file replaced at the same URL. Stage and the other storefronts cache
  `/media/` and `/images/` for one hour because some filenames are reused. The media and Django static
  locations cache file metadata and open descriptors per worker, with checks every 30 seconds on access.
- All storefronts, including stage, serve build assets from `.docker/static/` and cache successful
  `/_next/image` responses in `next_image` for up to 30 days, keyed by the image's `url`, `w` and `q` and the format
  that `Accept` chooses, so that other query parameters don't add entries. `/_next/image` answers 400 to an image URL with a
  fragment or a query other than `?v=` and 16 lowercase hex digits (`$next_image_url_allowed` in `nginx.conf`).
  Made-up versions of that format would each be optimized anew, so cache misses go through a loopback server in
  `nginx.conf` (`127.0.0.1:8099`) that limits them per client address: 10 a second, a burst of 200 with the second
  half delayed, then 429 (`limit_req_zone next_image_misses`). Cache hits don't count. Stage HTTPS responses carry
  `X-Robots-Tag: noindex`.
- Every HTTPS response of the sites carries `X-Content-Type-Options: nosniff` (`snippets/security-headers.conf`,
  stage's `snippets/stage-headers.conf`), so that browsers never run an uploaded file as a script or a style sheet.
  Django and Next.js send it themselves, so nginx adds it only to responses without it (`$nosniff` in `nginx.conf`),
  such as the files it serves and its own error pages.

# TLS certificates

certbot gets the certificates of the sites from Let's Encrypt and renews them. It proves a domain with its webroot
method in one directory for all of them, `/var/www/letsencrypt`: it puts the challenge into
`.well-known/acme-challenge/` there, and every port 80 server of nginx serves that path from it with
`snippets/acme-challenge.conf`, the default server too. The other requests on port 80 are redirected to HTTPS from
`location /`, not from the server level, where a `return` would answer before any location. The HTTPS servers don't
serve `.well-known/` at all. `certbot.timer` checks the certificates twice a day and renews those that expire
within 30 days. When renewal or the reload after it breaks, the [health check](#health-check) raises the certificates
before they expire. The `certbot` tag enables the timer and installs
`/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh`, so that nginx serves a renewed certificate:

```sh
#!/bin/bash
systemctl try-reload-or-restart nginx
```

The playbook gets the certificates itself. Each certificate is named after its first domain, the
`/etc/letsencrypt/live/<name>/` the nginx site names, and its other domains are aliases that the site redirects:
`server_certificates` in the role's defaults lists the names, and `server_certificate_aliases` in the inventory lists
the aliases. A run requests a certificate that an enabled site lacks, and expands one with `--expand` when the inventory
lists an alias it lacks. Before that, it checks that every name of the certificate reaches this server over HTTP, the
way Let's Encrypt asks. A name that doesn't, because its DNS still points at the old server, makes the run skip that
certificate, and its sites stay off until a run after the DNS switch. A certificate that has all its names is never
touched, and a run never removes a name from one.

Until a site has its certificate, nginx can't load its configuration, so the playbook leaves it disabled, and the
default server answers Let's Encrypt for its names. Don't point `server_certbot_server` at a test or staging ACME
server on a real server: the certificates it issues count as present, and the run never replaces them.

Moving to a new server, you can also copy all of `/etc/letsencrypt`, so that the sites start before the DNS switch.
`tar` keeps the links from `live/` to `archive/`, and the settings in `renewal/` already name the shared directory:

```sh
sudo tar -C /etc -czf letsencrypt.tgz letsencrypt    # on the old server
sudo tar -C /etc -xzf letsencrypt.tgz                # on the new one
```

A certificate by hand, the way the playbook requests it:

```sh
certbot certonly --webroot -w /var/www/letsencrypt --cert-name janome.club -d janome.club -d www.janome.club
```

A new site's port 80 server includes `snippets/acme-challenge.conf` and redirects from `location /`, like the others.

# PostgreSql setup\*

\* Production's database runs on the hosting's own server, so this step is skipped there. That server's settings are
changed in the hosting's panel.

With `server_postgresql: true` in `inventory.yml`, the `postgresql` tag installs Debian's PostgreSQL and writes
`server_postgresql_settings` of [the server role's defaults](ansible/roles/server/defaults/main.yml) into each
cluster's `conf.d/sewing-world.conf`. They are production's settings where they differ from PostgreSQL's defaults,
each with its reason. Keep them in step with the hosting's panel, and scale the memory sizes to what the database gets
on this server. A change of them restarts PostgreSQL once `postgres -C` has read them without an error.

Create necessary roles and databases:

```sql
CREATE ROLE andrey SUPERUSER LOGIN;
CREATE ROLE nikolays SUPERUSER LOGIN;
CREATE ROLE sworld LOGIN;
CREATE DATABASE sworld OWNER andrey;
CREATE DATABASE sworld_dev OWNER andrey;
```

Permit database login without password to `sworld` in `/etc/postgresql/*.*/main/pg_hba.conf`:

```
local   all             sworld                                  trust
```

Import data from backup:

```sh
cat sworld.db | psql sworld
```

The settings load `pg_stat_statements`. Its query statistics are read in a database that has the extension:

```sql
CREATE EXTENSION pg_stat_statements;
```

# UWSGI setup

Create `/etc/systemd/system/uwsgi@.socket`:

```ini
[Unit]
Description=Socket for uWSGI app %i

[Socket]
ListenStream=/run/uwsgi/%i.socket
SocketUser=sworld
SocketGroup=www-data
SocketMode=0660

[Install]
WantedBy=sockets.target
```

Create `/etc/systemd/system/uwsgi@.service`:

```ini
[Unit]
Description=%i uWSGI app
After=syslog.target

[Service]
ExecStart=/usr/bin/uwsgi \
        --ini /etc/uwsgi/apps-available/%i.ini \
        --socket /run/uwsgi/%i.socket
User=sworld
Group=sworld
Restart=on-failure
KillSignal=SIGQUIT
Type=notify
StandardError=syslog
NotifyAccess=all

[Install]
WantedBy=multi-user.target
```

`/etc/tmpfiles.d/uwsgi.conf` creates `/run/uwsgi` for an app that is started without its socket unit and binds
the socket itself. Such a socket belongs to the group `sworld`, and nginx cannot connect to it, so start every app
through its socket unit:

```
d /run/uwsgi 0755 sworld www-data -
```

Create an ini file in `/etc/uwsgi/apps-available` for each app: `prod` and `admin` of `www.sewing-world.ru`,
and `dev` of `dev.sigalev.ru`. **Do not** set any links in `apps-enabled`.

Typical application setup (`prod.ini`) looks as follows:

```ini
[uwsgi]
master = true
plugins = python3,logfile
chdir = /www/www.sewing-world.ru
virtualenv = /www/www.sewing-world.ru/.venv
module = sewingworld.wsgi:application
need-app = true
single-interpreter = true
lazy-apps = true
processes = 6
threads = 4
thunder-lock = true
buffer-size = 8192
uid = sworld
gid = sworld
chmod-socket = 660
env = PYTHONIOENCODING=UTF-8
env = PROMETHEUS_METRICS_PORTS=9110-9115
harakiri = 60
vacuum = true
max-requests = 5000
reload-on-rss = 600
touch-chain-reload = /www/www.sewing-world.ru/.touch_reload
logger = file:/www/www.sewing-world.ru/logs/uwsgi_error.log
log-date = true
disable-logging = true
log-5xx = true
log-slow = 2000
stats = 127.0.0.1:9191
stats-http = true
```

`touch .touch_reload` in the site directory reloads the workers one by one, which needs `lazy-apps`, and restarts
the [ASGI app](#asgi-setup). With `need-app`, uWSGI stops when Django cannot be loaded, also on such a reload, and
systemd starts it again until the code loads. The API runs mostly Python, which a process runs on one core at a
time, so `prod` has 6 processes of 4 threads rather than 3 of 8. uWSGI logs only failed requests and those slower than 2 seconds, nginx logs them all.
Keep `harakiri` a little shorter than nginx's `uwsgi_read_timeout`. The bundled nginx configuration waits 65 s for
`prod` and `dev`, which have a 60 s worker limit. The admin vhost waits 310 s for `admin`, which has a 300 s limit.

The admin site (`admin.ini`) is the same with `env = ADMIN=True`, `processes = 2`, `harakiri = 300` for exports and
labels, and without `stats`, and it logs to `admin_uwsgi_error.log`. `dev.ini` has `processes = 1` and
`threads = 2`. Reload it after a pull with `touch /www/dev.sigalev.ru/.touch_reload`.

`PROMETHEUS_METRICS_PORTS` are the app's own ports for the Prometheus exporters of its workers, one per process:
9110–9115 for `prod` and 9120–9121 for `admin`, see [Prometheus](#prometheus). `dev` has none and exports nothing.

Each application should be:

```sh
systemctl enable uwsgi@app.socket
systemctl start uwsgi@app.socket
systemctl enable uwsgi@app
systemctl start uwsgi@app
```

where `app` is the name of the uwsgi configuration file. Start it once its site is deployed, see
[Environment setup](#environment-setup).

# Celery setup

`/etc/systemd/system/celery@.service`

```ini
[Unit]
Description=Celery worker for %I
Wants=redis-server.service
After=network.target redis-server.service

[Service]
User=sworld
Group=sworld
Type=forking
EnvironmentFile=-/etc/celery/%i_worker
ExecStart=/bin/sh -c "$$VIRTUALENV/bin/celery multi start $CELERYD_NODES $CELERYD_OPTS"
ExecStop=/bin/sh -c "$$VIRTUALENV/bin/celery multi stopwait $CELERYD_NODES"
ExecReload=/bin/sh -c "$$VIRTUALENV/bin/celery multi restart $CELERYD_NODES $CELERYD_OPTS"

[Install]
WantedBy=multi-user.target
```

Each node of `celery multi` keeps its own pid file, by default `/run/celery/<node>.pid`. A `--pidfile` without
`%n` would give all the nodes one file, and only the first of them would start.

`/etc/systemd/system/celery_beat@.service`:

```ini
[Unit]
Description=Celery beat for %I
Wants=redis-server.service
After=network.target redis-server.service

[Service]
User=sworld
Group=sworld
Type=forking
EnvironmentFile=-/etc/celery/%I_beat
PIDFile=/run/celery/%I_beat.pid
ExecStart=/bin/sh -c "$$VIRTUALENV/bin/celery $CELERYD_OPTS beat --detach --pidfile=/run/celery/%I_beat.pid $CELERYD_BEAT_OPTS"
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

systemd stops beat with SIGTERM to the process in `PIDFile`, so the unit needs no `ExecStop`, and starts it again
when it dies: nothing is scheduled while it is down. The workers' unit can't do the same, as `celery multi` leaves no
process for systemd to follow; the [health check](#health-check) reports a node that stopped. Their `stopwait` lets
running tasks finish for the 90 seconds of the default `TimeoutStopSec`. A longer one, up to the 300 s
`--time-limit`, would keep every node down meanwhile, the priority queue's login codes included.

The units read their settings from `/etc/celery`. `prod_worker` starts a node for each queue but `import`, see
[The import worker](#the-import-worker):

```sh
VIRTUALENV=/www/www.sewing-world.ru/.venv
CELERYD_NODES=priority integrations revalidation default
CELERYD_OPTS=-Q:priority priority -Q:integrations integrations -Q:revalidation revalidation -Q:default default,celery --workdir=/www/www.sewing-world.ru --app=sewingworld --logfile=/www/www.sewing-world.ru/logs/celery_%n.log --loglevel=INFO --verbose --events --time-limit=300 --concurrency=2 --concurrency:priority,integrations=4
```

`prod_beat`:

```sh
VIRTUALENV=/www/www.sewing-world.ru/.venv
CELERYD_OPTS=--workdir=/www/www.sewing-world.ru/ --app=sewingworld
CELERYD_BEAT_OPTS=--logfile=/www/www.sewing-world.ru/logs/celery_beat.log --loglevel=INFO --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

`/etc/tmpfiles.d/celery.conf`:

```
d /run/celery 0755 sworld www-data -
```

Set proper permissions, otherwise services will fail to start:

```sh
mkdir /run/celery
chown sworld:www-data /run/celery
```

Once the site is deployed, see [Environment setup](#environment-setup):

```sh
systemctl enable --now celery@prod celery_beat@prod celery_drain@prod-import
```

## The import worker

The 1C import (`shop.tasks.import1c`, 15-20 minutes) runs on the `import` queue, whose worker has a unit of its own,
`celery_drain@prod-import` (`server_celery_drain_workers` of the role), so that a deploy doesn't cut it short. A
restart through `celery multi`, as of `celery@prod`, waits for the running tasks only until systemd's stop timeout and
then kills them. This unit runs a single worker, `import@<host>`:

`/etc/systemd/system/celery_drain@.service`:

```ini
[Unit]
Description=Celery worker %i, which finishes its task before it stops
Wants=redis-server.service
After=network.target redis-server.service

[Service]
User=sworld
Group=sworld
Type=simple
EnvironmentFile=/etc/celery/%i_drain
ExecStart=/bin/sh -c 'exec "$$VIRTUALENV/bin/celery" $$CELERYD_OPTS'
KillMode=mixed
TimeoutStopSec=50min
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
```

`/etc/celery/prod-import_drain`:

```sh
VIRTUALENV=/www/www.sewing-world.ru/.venv
CELERYD_OPTS=--workdir=/www/www.sewing-world.ru --app=sewingworld worker -n import@%h -Q import --logfile=/www/www.sewing-world.ru/logs/celery_import.log --loglevel=INFO --events --time-limit=300 --concurrency=1
```

SIGTERM to the worker is Celery's warm shutdown: it takes no more tasks and exits once the running one has finished.
`deploy-backend`, and the role when the unit or its settings change, send it to the worker alone (`systemctl kill
--kill-whom=main --signal=SIGTERM`) and don't wait: systemd starts the worker again on the new code after it exits
(`Restart=always`). Meanwhile the import runs the previous code against a database that the deploy may have migrated,
so a migration of products, prices or stock is best deployed when no import runs (the admin's top bar shows it).
`KillMode=mixed` keeps SIGTERM from the pool's process, which would end the task. `systemctl stop` or `restart`, and
a reboot, wait for the import up to `TimeoutStopSec` (`server_celery_drain_stop_timeout`), longer than the task's
time limit, `ImportRun.TIME_LIMIT`.

A run whose worker is killed anyway stays active, which holds back the next imports and stock corrections. The worker
marks it failed when it starts again (`abandon_interrupted_import()` in `shop/tasks/stocks.py`), and posts that to the
staff channel; otherwise it counts as dead `ImportRun.STALE` after its start.

## Health check

The marketplace tasks and SMS sending record their health themselves (see [shop/health.py](../shop/health.py)), but
nothing inside Celery can report that Celery stopped. A timer outside Celery runs `manage.py check_health` every two
minutes. The command:

- sends a heartbeat task through each queue; a queue that leaves it waiting too long (`priority` 5 minutes, `import`
  3 hours, the others 30) is a problem, and so is a broker that doesn't take it;
- raises beat when no periodic task has run for 15 minutes;
- raises the scheduled marketplace operations that have gone without a success for too long, and Wildberries tokens
  about to expire;
- raises Grafana when its watchdog stopped beating, see [Grafana alerts](#grafana-alerts);
- raises the database server's connections at 80% of the slots ordinary roles may use (a warning from 70%), counted
  across all its databases, with what holds them by `application_name` (set per process in
  [sewingworld/settings/\_\_init\_\_.py](../sewingworld/settings/__init__.py)). It ends below 70%;
- on a site whose `.env` has a restic repository, reads the outcomes of the [backup host](#backup-host)'s maintenance
  from it every 10 minutes, through its rest-server. A job that failed is raised with the end of its log; one that
  hasn't succeeded for too long (`fresh` 3 hours, `prune` 30, `verify` 8 days) is raised as stopped; a repository
  that can't be read three times in a row, because the backup host or its rest-server doesn't answer, is raised too;
- once an hour, asks nginx on 127.0.0.1:443 for each [TLS certificate](#tls-certificates) that the sites in
  `/etc/nginx/sites-enabled` name, by the certificate's name, and verifies what it serves as a browser would. A
  certificate with a quarter of its lifetime left is a warning, with a sixth (15 of 90 days) a problem, long after
  certbot should have renewed it; one that a browser refuses is a problem at once.

It mails the managers and posts to the staff channel directly, so it still works when Celery, Redis or beat is down.
A post that Telegram refuses goes to the `notify_staff` task, which retries it for up to two days; it waits in the
queue while Celery is down. Only when neither mail nor Telegram took a notice of raised problems does the command
leave them unraised, so that its next run sends the notice anew.
The admin's top bar has an indicator for each group: the integrations; the system, that is this check itself (raised
when it stops running), Grafana, the database connections, the backups and the sites' certificates; and Celery's
queues. The system's problems are posted to the staff channel only, not mailed to the managers. The managers can turn
either channel off in the admin's "Оповещения менеджеров" (the "Мониторинг" group); a notice that no channel left on
takes, such as the system's with only mail on, goes to the alerts channel (`TELEGRAM_ALERTS_CHAT`, or the staff
channel without it). `--dry-run` only reports, the connections' holders and the certificates' expiry included.

`/etc/systemd/system/health_check@.service`:

```ini
[Unit]
Description=Health check for %i
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=sworld
Group=sworld
WorkingDirectory=/www/%i
CacheDirectory=health_check
Environment=RESTIC_CACHE_DIR=%C/health_check
ExecStart=/www/%i/.venv/bin/python manage.py check_health
```

`/etc/systemd/system/health_check@.timer`:

```ini
[Unit]
Description=Health check for %i every 2 minutes

[Timer]
OnCalendar=*:0/2
Persistent=true

[Install]
WantedBy=timers.target
```

```sh
systemctl enable --now health_check@www.sewing-world.ru.timer
```

# ASGI setup

The admin's instant notices, such as "someone took the lock of this order", reach open admin pages over event streams
that stay open (see [sewingworld/admin_events.py](../sewingworld/admin_events.py)). Each open page would hold one of
the few workers of the admin's uWSGI app, so nginx passes `/admin/events/` to `admin_events`, an app that runs
Django under ASGI with uvicorn. Until it runs, uWSGI answers that path with 204, and the pages learn of a lost lock
within 30 seconds instead.

`/etc/systemd/system/asgi@.socket`:

```ini
[Unit]
Description=Socket for ASGI app %i

[Socket]
ListenStream=/run/asgi/%i.socket
SocketUser=sworld
SocketGroup=www-data
SocketMode=0660

[Install]
WantedBy=sockets.target
```

`/etc/systemd/system/asgi@.service`:

```ini
[Unit]
Description=%i ASGI app
Requires=asgi@%i.socket
After=network.target redis-server.service

[Service]
User=sworld
Group=sworld
EnvironmentFile=/etc/asgi/%i
ExecStart=/bin/sh -c 'cd "$$SITE_DIR" && exec "$$SITE_DIR/.venv/bin/uvicorn" "$$APP" --fd 3 --log-level warning --no-access-log --timeout-graceful-shutdown 5'
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`/etc/asgi/admin_events`:

```
SITE_DIR=/www/www.sewing-world.ru
APP=sewingworld.asgi:application
PYTHONIOENCODING=UTF-8
ADMIN=True
```

uvicorn doesn't reload by itself. `touch .touch_reload` after a pull restarts it too, through a path unit that
watches the file, `/etc/systemd/system/asgi-reload-admin_events.path`:

```ini
[Unit]
Description=Watch the deploys of ASGI app admin_events

[Path]
PathChanged=/www/www.sewing-world.ru/.touch_reload
Unit=asgi-reload@admin_events.service

[Install]
WantedBy=multi-user.target
```

and `/etc/systemd/system/asgi-reload@.service`:

```ini
[Unit]
Description=Restart ASGI app %i after a deploy

[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl try-restart asgi@%i.service
```

`/etc/tmpfiles.d/asgi.conf`:

```
d /run/asgi 0755 sworld www-data -
```

Once the site is deployed, see [Environment setup](#environment-setup):

```sh
mkdir /run/asgi
chown sworld:www-data /run/asgi
systemctl enable --now asgi@admin_events.socket asgi@admin_events asgi-reload-admin_events.path
```

The notices go through the Redis of the Celery broker, `ADMIN_EVENTS_REDIS_URL` in `.env` names another one. The
playbook's tags `uwsgi` and `asgi` set the app up, `nginx` its location.

# Environment setup

All sites are located in `/www` folder. The following description is included for general reference.

The backend is on the `main` branch only, and is deployed from GitHub Actions or on the server with `deploy-backend`,
see [Backend deployment](#backend-deployment). Its production checkout is
`/www/www.sewing-world.ru`, which runs the API, the admin site and Celery for all the sites (see
[UWSGI setup](#uwsgi-setup) and [Celery setup](#celery-setup)), and `/www/dev.sigalev.ru` is the development one.
Every other branch of this repository is a storefront, never a copy of the backend: see
[Frontend deployment](#frontend-deployment). A backend checkout has its Python virtualenv in `.venv`, which uv fills
from `uv.lock`. On a new server the playbook does all of this, for each site whose secret files are in the
[vault](ansible/README.md#secrets), with the repository of `server_git_repository` in the inventory. By hand, initialize
the checkout in the directory created by Ansible. The directory can already contain the storefront's `.docker/` tree.
uWSGI's Python plugin runs Debian's Python, so the venv must use the same one:

```sh
cd /www/www.sewing-world.ru
git init -b main
git remote add origin https://github.com/andreynovikov/django-shop.git
git fetch origin main
git switch -c main --track origin/main
UV_PYTHON_DOWNLOADS=never uv sync --locked --no-dev --compile-bytecode --python /usr/bin/python3
mkdir media static logs .cache import
sudo chown -R sworld:www-data media static .cache import
sudo chown -R sworld:adm logs
sudo chmod 2775 media static .cache import
sudo chmod 2750 logs
sudo chown root:sworld .env*
sudo chmod 640 .env*
```

The [service user](#service-user) writes only those directories: the uploads, the collected static files, the logs,
the file cache of the sitemap with the database of cities by IP address, and the files of the 1C import. The code
belongs to whoever deploys it and is read-only for the service. Only root and the service user can read the secrets,
so run `manage.py` as that user:

```sh
sudo -u sworld .venv/bin/python manage.py migrate
sudo -u sworld .venv/bin/python manage.py collectstatic --noinput
```

`.env` holds all the secrets, the credentials of the integrations (SMS gateways, marketplaces, mailing, 1C) included,
which [settings/integrations.py](../sewingworld/settings/integrations.py) reads from it.

The staff channel in Telegram gets new express orders and reservations, the 1C import's start, result and failure,
and the problems of the integrations, SMS and Celery and their end from a bot. Which of the managers' notices go by
mail, SMS or Telegram is chosen in the admin's "Оповещения менеджеров" (`StaffNotification`), a fixed list of events:
`TELEGRAM_BOT_TOKEN` is the token @BotFather gives, `TELEGRAM_STAFF_CHAT` the channel's id (`-100…`) or its `@name`
if it is public. Add the bot to the channel as an administrator allowed to post. A private channel's id shows in the
`getUpdates` of the bot once it is added and a message is posted, or in the channel's link in Telegram's web client.
Without these keys nothing is posted.

The same bot posts Grafana's alerts to a channel of their own, `TELEGRAM_ALERTS_CHAT`, see
[Grafana alerts](#grafana-alerts).

The service user cannot write `__pycache__` into the code either, and without compiled files Python compiles each
module again at every start. `--compile-bytecode` above compiles the packages, and after each `git pull` by hand
compile the code as yourself (`deploy-backend` does it itself):

```sh
.venv/bin/python -m compileall -q -x '/\.venv/' .
```

# Backend deployment

`/usr/local/bin/deploy-backend` deploys a commit of `main` to the production checkout `/www/www.sewing-world.ru`
(`server_backend_deploy_site`). The `deployment` and `backend` Ansible tags install it from
[its template](ansible/roles/server/templates/deploy-backend.j2). It:

1. fetches `main` and checks the commit out with `git reset --keep`, as the owner of the checkout, keeping the
   [emergency amendments](#emergency-amendments);
2. runs `uv sync --locked --no-dev --compile-bytecode` and compiles the code, as that owner;
3. runs `manage.py check` for the API and for the admin (`ADMIN=True`), then `migrate` and `collectstatic`, as the
   [service user](#service-user);
4. touches `.touch_reload`, which reloads the workers of the uWSGI apps one by one and restarts the ASGI app,
   restarts Celery and its beat, and tells the [import worker](#the-import-worker) to restart once its running task,
   the 1C import, has finished;
5. waits 30 seconds (`server_backend_deploy_settle`), then checks that these services run and have not restarted by
   themselves. An import worker still busy with its task is a warning: it runs the task on the previous code and
   restarts on the new one after it.

When a step before the restart fails, it puts the previous commit back with its packages and restarts nothing.
Migrations applied before a failed `migrate` stay. A service that fails after the restart is reported, not undone:
see `journalctl -u uwsgi@prod` and the logs in `logs/`.

To deploy from GitHub, open Actions → Backend deploy → Run workflow on `main`. It deploys the head of `main`, or the
commit given, which must be on `main` and must have passed the Tests workflow, or have the same tree as a commit that
has. The merge of a pull request whose branch was up to date with `main` has the tree of the branch's head, so it
deploys right away, without waiting for its own Tests run. An earlier commit rolls back to it. A rollback leaves the
database migrated: when the commits it leaves out have migrations, the run warns, and if the older code can't work
with them, deploy the newer commit again, unapply them with `manage.py migrate <app> <migration>`, then roll back.

On the server, `sudo deploy-backend` deploys the head of `main`, and `sudo deploy-backend <commit>` another commit.
The deploy runs as the unit `deploy-backend.service`: a dropped connection or Ctrl-C stops only its output, and a
second deploy can't start meanwhile. Its output is in `/run/deploy-backend.*` while it runs. `journalctl -t
deploy-backend` lists each deploy with its result.

## Emergency amendments

A fix can still be made right in the checkout on the server and applied with `touch .touch_reload`, plus
`sudo systemctl restart celery@prod celery_beat@prod` when Celery runs the code, and `sudo systemctl kill
--kill-whom=main --signal=SIGTERM celery_drain@prod-import` for the import. Commit the same fix to `main`
afterwards. A deploy treats such changes this way:

- A changed or new file that the deployed commit has with the same content, because the fix reached `main`, is taken
  over by the commit.
- A changed file that the deploy doesn't touch stays changed. The run warns about it, so that it isn't forgotten.
- A changed file that the deploy changes otherwise, or an untracked file where the commit adds one, stops the deploy
  before anything changes. Commit the amendment to `main`, or undo it on the server (`git diff`, then
  `git checkout -- <file>`), and deploy again.
- A commit made on the server that `main` lacks stops it too: push it to `main`, or move it to a branch of its own.

Deploying by hand still works: `git pull`, then the steps of [Environment setup](#environment-setup) (`uv sync`,
`migrate`, `collectstatic`, compiling), `touch .touch_reload` and restarting Celery. For `deploy-backend`, the checkout
must stay on `main`, with no merge or rebase in progress.

## The deploy key

GitHub logs in as the `deploy` account, as the storefront deploys do, but with a key of its own whose forced command
is `deploy-backend`, so the key can only deploy a commit of `main`. The account may run that script as root
(`/etc/sudoers.d/deploy-backend`), and the script runs git and uv as the owner of the checkout and `manage.py` as the
service user. The key's private half is the secret `BACKEND_SSH_PRIVATE_KEY` of the GitHub environment `backend`,
which only `main` may use, see [GitHub settings](#github-settings). To make one:

```sh
ssh-keygen -t ed25519 -N '' -C github-backend-deploy -f backend-deploy
gh secret set BACKEND_SSH_PRIVATE_KEY --env backend < backend-deploy
```

Put the contents of `backend-deploy.pub` into `server_backend_deploy_ssh_public_key` of `inventory.yml`, run the
`deployment` tag, and delete both files. A new server gets the same key from the inventory.

# Frontend deployment

The Next.js frontends are branches of this repository, one per site. They run on the server as Docker containers,
built by GitHub Actions:

| Branch | Directory                 | NAME   | Port |
|--------|---------------------------|--------|------|
| sworld | /www/www.sewing-world.ru  | sworld | 4104 |
| sworld | /www/cartzilla.sigalev.ru | stage  | 4004 |
| family | /www/familysew.ru         | family | 4101 |
| janome | /www/janome.club          | janome | 4103 |
| singer | /www/singer.ru            | singer | 4102 |
| dortak | /www/dor-tak.ru           | dortak | 4105 |

Stage uses the `sworld` image with its own deployment name and port. It runs every push before the tests, with
production's configuration and API, so nginx asks for a login of `/etc/nginx/htpasswd` there (the `basic_auth`
include), as on the stats site. The `deployment` Ansible tag installs the
shared Compose file from `main` at `/etc/sworld/storefront-compose.yaml`. The deploy script sets each site's Compose project
directory, so `templates/` supplies XML feed templates and `.docker/` holds the static files nginx serves.
nginx proxies everything else to `127.0.0.1:<port>`. Keep site-specific feed templates in place and update them
when they change.
[Shared Compose source](ansible/roles/server/files/docker-compose.yaml)

Each branch has its own `.github/workflows/frontend.yml`. Every push to the branch runs lint and type checks, builds
the image, and pushes it to `ghcr.io/andreynovikov/<branch>`. The image is tagged with
the commit's date in Moscow time and its short hash, such as `2026.11.11-7f57710`, and with `latest`. sworld also
runs the Playwright tests and deploys every push to stage.

To deploy a frontend to production, open Actions → Frontend CI → Run workflow on GitHub and choose its branch. The
deploy command pulls the image for that commit, runs Compose with builds disabled, and waits until the storefront
answers on its port (any HTTP status). The run fails if the image is unavailable, if the storefront doesn't answer
within `server_frontend_ready_timeout` (120 seconds), printing the container's status and last log lines, and on
sworld also unless the push of that commit passed the Playwright tests (its `test` job, in any attempt): the image is
built alongside them, so that stage gets every push. A storefront that doesn't answer has already replaced the
previous one, so roll back as below. To roll back, re-run an earlier deploy run (GitHub allows re-runs for 30 days) or start an earlier
image on the server. The registry keeps the images of those 30 days, see [GitHub settings](#github-settings). Choose an image with runtime UID/GID support so it can write to the `sworld`-owned asset
directory.
`docker images` lists the images on the server. The images are public and hold no secrets, so pulling another one
needs no login. The repository and the registry are `server_git_repository` and `server_frontend_registry` of the
inventory. To start a local image manually, supply the branch name and the host UID and GID:

```sh
tag=IMAGE_TAG
STOREFRONT_UID=$(id -u sworld) && STOREFRONT_GID=$(id -g sworld) &&
  export STOREFRONT_UID STOREFRONT_GID &&
  NAME=janome PORT=4103 STOREFRONT_BRANCH=janome IMAGE="ghcr.io/andreynovikov/janome:$tag" \
  docker compose --env-file /dev/null -f /etc/sworld/storefront-compose.yaml \
  --project-directory /www/janome.club up -d --no-build --pull never
```

The `frontend.yml` on `main` only puts the Run workflow button on the Actions page: GitHub shows it only for workflows
on the default branch. Run on `main`, it fails.

## Storefront configuration

The images hold no configuration (older ones still contain a `.env`, which the mounted file overrides, so a
rollback to them works too). Each deployment directory has its own `.env.storefront`, the same content as the
`ENV_FILE` secret of the branch's GitHub environment (see [GitHub settings](#github-settings)); stage's is a copy of
sworld's. The shared Compose file mounts it read-only into the container as `/app/.env.local`, where Next.js reads it
at start, and the container refuses to start without it. The build reads `ENV_FILE` the same way, as a secret that
is mounted only while it runs and stays out of the image's layers. The playbook writes the file from
`vault_storefront_env` of the [vault](ansible/README.md#secrets), stage's from sworld's, and recreates a running
container whose file changed. By hand, create it before the first deploy, as root and readable only by root and the
service user:

```sh
sudo install -o root -g sworld -m 640 /dev/null /www/janome.club/.env.storefront
sudoedit /www/janome.club/.env.storefront
```

A run with a vault replaces a file edited by hand with the vault's, so change the vault instead. The `deployment`
Ansible tag resets the owner and mode of existing files. The deploy account runs Compose but cannot
read them: the Docker daemon mounts the file, and the storefront reads it as the service user.

`API_TOKEN` is a DRF token (admin: Auth Token) of an account with the `shop.view_integration` permission, which the
XML feeds need to read the integrations and their products. `/api/v0/stocks/`, each supplier's exact stock, is for
staff accounts with `shop.view_stock` only.

Server-only settings (`API_SERVER`, `API_TOKEN`, `FRONTEND_KEY`, `REVALIDATION_TOKEN`) take effect when the container
is recreated: the playbook does that after changing the file. By hand, change the file, then run the manual start
command above with the running image's tag (`docker inspect
--format '{{.Config.Image}}' nextjs-<NAME>`) and `--force-recreate`. A deploy of the same image doesn't recreate it,
and `docker restart` may keep the old file if the editor replaced it rather than writing into it. Change `ENV_FILE` too,
so the next build uses the same values: `github-env.yml` sets it from the vault, see
[Secrets](ansible/README.md#secrets). The `NEXT_PUBLIC_*` settings are compiled
into the browser code, and the build also renders pages and the image settings from `API_SERVER`, `API_TOKEN` and
`FRONTEND_KEY`. So a change of those needs a new build as well: change `ENV_FILE` and the file on the server, then push a
commit or re-run the last push's workflow run, and deploy the new image.

## Storefront service user

All storefronts use the host's service account. On each deploy, the deploy script resolves the account's UID and
GID and passes them through the shared Compose file as `STOREFRONT_UID` and `STOREFRONT_GID`.
The image uses those IDs for asset sync and Next.js, including its on-disk caches. This mapping assumes rootful
Docker without user namespace remapping. Keep Django's code, configuration and sockets outside the frontend
bind mounts.

Run the `deployment` tag from `deploy/ansible` to create the configured storefront directories and their
`sworld`-owned `.docker/` trees, to write their [configuration](#storefront-configuration), and to install the shared
Compose file and deploy script. Rerun this tag after changing the shared configuration or the storefront list.

The tag also starts a storefront that has no container yet, with the deploy script, as GitHub Actions does. It starts
the image that the last Run workflow of the branch deployed, which it finds through GitHub's API, or the latest build
for stage and for a branch never deployed. `server_frontend_tags` in the inventory names another tag. A storefront
with `feeds` in `server_frontend_sites` first gets the XML feed templates of its branch's `templates/xml/`; templates
already in the directory are kept.

```sh
ansible-playbook -i inventory.yml site.yml --limit server.example.ru -K --tags deployment
```

Verify the running Node process and directory ownership on the host. Substitute the appropriate container name for
another storefront:

```sh
container_pid=$(docker inspect --format '{{.State.Pid}}' nextjs-stage)
ps -o uid=,gid=,args= -p "$container_pid"
id sworld
stat -c '%u:%g %n' /www/cartzilla.sigalev.ru/.docker
```

Check that nginx serves a static asset, and revalidate a cached stage page to confirm Next.js can write the
regenerated response under `/app/.next/server/route-cache/`.

## Emergency local build

- `BUILD_CONTEXT` points to the storefront source checkout containing its Dockerfile.
- `--project-directory` points to the deployment directory, where Compose resolves the `.docker/` and `templates/`
  bind mounts and `.env.storefront`. The build reads that file as a secret, as the container does, so the
  checkout needs no `.env` (the Dockerfile's `.dockerignore` leaves out any `.env*` file).

Both paths can point to the same directory. If the frontend source is already checked out in the deployment
directory, omit `BUILD_CONTEXT`. It defaults to `.` relative to `--project-directory`.

Set `STOREFRONT_BRANCH` to the source branch. The stage example below uses a separate `sworld` checkout.

```sh
(
  set -e
  export NAME=stage PORT=4004 IMAGE=sworld:emergency-stage
  export BUILD_CONTEXT=/path/to/sworld-checkout STOREFRONT_BRANCH=sworld
  STOREFRONT_UID=$(id -u sworld)
  STOREFRONT_GID=$(id -g sworld)
  export STOREFRONT_UID STOREFRONT_GID

  docker compose --env-file /dev/null -f /etc/sworld/storefront-compose.yaml \
    --project-directory /www/cartzilla.sigalev.ru build app
  docker compose --env-file /dev/null -f /etc/sworld/storefront-compose.yaml \
    --project-directory /www/cartzilla.sigalev.ru up -d --no-build --pull never
)
```

Compose passes `STOREFRONT_BRANCH` as the Dockerfile's `entity` build argument and tags the build with `IMAGE`.
The container uses that image reference when it starts.
Use the branch, deployment name, port and directory from the table.

## GitHub settings

- Environments `sworld`, `family`, `janome`, `singer` and `dortak`, one per branch, each limited to its
  branch. Each holds the secret `ENV_FILE`, the frontend's `.env`. The build job passes it to the Docker build as a
  secret, which Next.js needs to compile the `NEXT_PUBLIC_*` settings and to render pages, and sworld's tests build
  with it too. It doesn't end up in the image: the server has its own copy, see
  [Storefront configuration](#storefront-configuration). sworld's stage runs the production image. Don't add required reviewers: they would also hold
  up the build job, which reads the environment without deploying to it.
- No repository secret `ENV_FILE`: a job falls back to it when its environment has none, and would build a frontend
  with another one's `.env`.
- Environment `backend`, limited to the branch `main` (Deployment branches and tags → Selected branches), for the
  [backend deployment](#backend-deployment). It holds the secret `BACKEND_SSH_PRIVATE_KEY`, see
  [The deploy key](#the-deploy-key). Required reviewers may be added: the workflow only deploys.
- Repository secrets `DEPLOY_HOST`, `SSH_PRIVATE_KEY` and `DEPLOY_HOST_KEY`, and the repository variable
  `DEPLOY_USER`: the ssh login of the deploy jobs, the backend's included. `DEPLOY_USER` is a variable, not a secret:
  GitHub hides a secret's value everywhere in the logs, and `deploy` is a word they use. The `deployment` tag
  provisions the default `deploy` account and installs the
  [restricted deployment command](ansible/roles/server/templates/deploy-frontend.j2). The key's forced command
  accepts a storefront name and an image tag. Set `DEPLOY_USER` to `deploy` when using this account. On a new server
  these keep working when `DEPLOY_HOST` is a DNS name rather than an address, the inventory has the public half of
  `SSH_PRIVATE_KEY` in `server_frontend_deploy_ssh_public_key`, and the vault has the old server's ssh host keys, which
  `DEPLOY_HOST_KEY` pins.
- The storefront packages of the GitHub Container Registry are public, since the images hold no configuration. The
  server pulls them without a login.
- [Clean images](../.github/workflows/clean-images.yml) deletes old storefront images every Monday, or with its Run
  workflow button. It keeps every image younger than 30 days, the 5 newest older ones of each storefront, `latest`
  and the image production runs. Until `DELETE` in the workflow is `true`, a run only lists in its summary what it would
  delete. The workflow's token may delete only from packages that give this repository the Admin role: in each
  package's settings, Manage Actions access.
- [PR review](../.github/workflows/pr-review.yml) runs automated code reviews on published pull requests while the
  repository variable `PR_REVIEW` is `on` (`gh variable set PR_REVIEW --body on`). It is off since December 2026 for
  its cost: the job is skipped, which passes the `review` check. Don't disable the workflow on GitHub instead, as the
  check would never report and every pull request would wait for it. The reviews use the
  repository secret `GEMINI_API_KEY` (from Google AI Studio). Their model, `gemini-4-neon` thinking at `medium`, has no
  free tier, so the key's project needs billing; each run reports the tokens it used as a notice. When Critical issues
  are found, it posts a request-changes review and fails the `review` check. A review that fails, comes back empty, or
  doesn't end with its verdict line fails the check too: the review posted says so, with Google's error when there is
  one (used-up credits, say), and pushing again or re-running the failed job reviews it anew. When `GEMINI_API_KEY` is
  missing, it emits a warning and passes without blocking the pull request. `run-gemini-cli` is pinned by its commit,
  as that step holds the API key and the token that writes to the pull request: to update it, take the commit of its
  newest release tag. A separate `PR review` ruleset on `main` requires the `review` check on pull requests (with
  repository admins allowed to bypass so direct pushes to `main` remain possible).
- The `Protected branches` ruleset lists the frontend branches by name. Update it when a branch is added or renamed.

# Database backups

The database provider keeps its own backups, these are ours in case the provider is lost. Every hour the production
server runs `manage.py backup_db`, which streams `pg_dump` output into a [restic](https://restic.net) repository
on our backup host, and once a day it adds the uploaded files of `media/`, which only the server has. restic encrypts, compresses and deduplicates it, so a daily full dump costs only what changed.
The production server can only add snapshots to the repository. `deploy/backup/maintain.sh` on the backup host
applies the retention policy, checks the repository and test-restores it weekly. It leaves the outcome of each run in
the repository, where the production server's [health check](#health-check) reads it, so that its alarms need no mail
from the backup host.

The repository is encrypted with its password. Keep it in the password manager and on paper: without it the backups
cannot be read.

There are four kinds of snapshots, with settings in `sewingworld/settings/backup.py`:

- **full**: once a day at 03:00, or on the first run after it, and after migrations. It holds the whole database with
  its schema, but not the rows of the `errors` and `django_celery_results` tables. Kept 14 days, 8 weeks and
  12 months.
- **hot**: every hour the full one isn't made. It holds only the rows of orders, order items, boxes, CDEK
  shipments, users, serials, favorites and price watches. Kept 48 hours. A restore thus loses at most an hour of
  these, but the catalog and all other tables come from the last full snapshot, up to a day old: see
  [Restore](#restore).
- **config**: `.env` and `.env.admin`, saved with each full snapshot.
  Kept 14 days and 12 months.
- **media**: `media/`, the uploaded files (product images, the file manager's files), saved with each full snapshot
  under the deployment's directory name as its host. Kept as full snapshots are, as their rows link to the files.
  Unchanged files cost nothing, but images don't compress, so the repository grows by the size of `media/`.
  `DB_BACKUP['MEDIA_EXCLUDE']` takes restic `--exclude` patterns of what needn't be kept.

## Backup host

Any Debian machine of ours with enough disk for about twice the database plus the size of `media/` (`du -sh` it
on the production server) and room for its growth. Besides the server it needs the tools for
maintenance and restore tests. `postgresql` must be at least the major version of the production server, take it
from apt.postgresql.org if Debian's is older:

```sh
apt install restic-rest-server restic jq apache2-utils postgresql
```

The packaged service runs as the `restic-rest-server` user. Maintenance runs as the same user, so that it can delete
what the server writes. Create the repository, its password, and the login of the production server. With
`--private-repos`, the login name is the repository directory:

```sh
mkdir -p /srv/restic /etc/db-backup
chown restic-rest-server: /srv/restic
openssl rand -base64 30 > /etc/db-backup/restic-password  # save it in the password manager
chown restic-rest-server: /etc/db-backup/restic-password && chmod 400 /etc/db-backup/restic-password
sudo -u restic-rest-server restic init --no-cache --repo /srv/restic/sworld --password-file /etc/db-backup/restic-password
htpasswd -B /etc/restic-rest-server/users.htpasswd sworld
sudo -u postgres createuser --createdb restic-rest-server  # for restore tests
```

Set `/etc/default/restic-rest-server` as follows and run `systemctl restart restic-rest-server`. The TLS
certificate is for the host name and must be readable by `restic-rest-server`. A self-signed one does, valid for
ten years, as the production server trusts it by `RESTIC_CACERT`. The `backup_host` role creates it when there is
none, for `backup_host_certificate_name` (the host's inventory name by default), and keeps one that is there. By
hand:

```sh
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
  -subj /CN=backup.example.ru -addext subjectAltName=DNS:backup.example.ru \
  -keyout /etc/restic-rest-server/key.pem -out /etc/restic-rest-server/cert.pem
chown root:restic-rest-server /etc/restic-rest-server/key.pem && chmod 640 /etc/restic-rest-server/key.pem
```

Open the port only to the production server. The `backup_host` role does it with nftables: ssh
(`backup_host_ssh_port`) is open to everyone, the port of restic-rest-server only to the addresses in
`backup_host_rest_server_clients`, and the rest is closed. Behind a router that forwards the port, check that the
production server's address still arrives as the source, rather than the router's.

ssh stays open to everyone, because the admins log in from changing addresses, so it takes keys only.
`/etc/ssh/sshd_config.d/10-backup-host.conf`, which sorts before the other files of `sshd_config.d`:

```
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
X11Forwarding no
AllowUsers andrey nikolays
ClientAliveInterval 60
ClientAliveCountMax 8
```

Authorize a key for each user in `AllowUsers` first, and keep a session open until a new login works. The role builds
`AllowUsers` from `backup_host_ssh_users`, by default the users of `backup_host_users` and `backup_host_adm_users`,
and stops before it changes sshd when one of them, or its own login, has no key in `~/.ssh/authorized_keys`.

`/etc/default/restic-rest-server`:

```
LISTEN = :8000
BACKUP_DIR = /srv/restic/
ARGS = "\
  --htpasswd-file /etc/restic-rest-server/users.htpasswd \
  --append-only --private-repos \
  --tls --tls-cert /etc/restic-rest-server/cert.pem --tls-key /etc/restic-rest-server/key.pem \
"
```

Copy `deploy/backup/*.sh` into `/usr/local/lib/db-backup/` and create `/etc/default/db-backup`. `DB_HOSTS`
lists the database names, `CONFIG_HOSTS` the project directory names of the deployments, `MEDIA_HOSTS` those of the
deployments with full dumps, whose media is saved. The `backup_host` role writes it from `backup_host_*_hosts`:

```sh
RESTIC_REPOSITORY=/srv/restic/sworld
RESTIC_PASSWORD_FILE=/etc/db-backup/restic-password
DB_HOSTS="sworld"
CONFIG_HOSTS="www.sewing-world.ru"
MEDIA_HOSTS="www.sewing-world.ru"
PGHOST=/var/run/postgresql
TMPDIR=/var/tmp  # restore tests unpack a full dump here, /tmp is in memory on Debian 13
```

Each run saves the end of its log as a snapshot tagged `maintenance`, `job:fresh` (`prune`, `verify`) and
`status:ok` or `status:failed`, under the backup host's name. `prune` keeps those of the last 7 days
(`KEEP_MAINTENANCE`), and always the newest of each job and status. To see them, as `restic-rest-server` with
the settings above:

```sh
restic snapshots --tag maintenance
restic dump latest /maintenance.log --tag job:verify
```

The production server reads them and raises the problems, see [Health check](#health-check). A backup host that can
send mail can also mail them: `ALERT_EMAIL` (with `bsd-mailx` and a mail transport), or a command in `ALERT_CMD`
that gets the subject as `$1` and the log on stdin. The `backup_host` role sets `ALERT_EMAIL` from
`backup_host_alert_email`, empty by default.

`/etc/systemd/system/db-backup@.service`:

```ini
[Unit]
Description=Backup maintenance: %i

[Service]
Type=oneshot
User=restic-rest-server
CacheDirectory=db-backup
Environment=RESTIC_CACHE_DIR=%C/db-backup
ExecStart=/usr/local/lib/db-backup/maintain.sh %i
```

Three timers start it: `db-backup@fresh.timer` with `OnCalendar=*:30`, `db-backup@prune.timer` with
`OnCalendar=12:00` and `db-backup@verify.timer` with `OnCalendar=Sun 13:00`. Each one looks like this:

```ini
[Unit]
Description=Backup maintenance: %i

[Timer]
OnCalendar=*:30
Persistent=true

[Install]
WantedBy=timers.target
```

Enable them with `systemctl enable --now db-backup@fresh.timer db-backup@prune.timer db-backup@verify.timer`.

The backup host must never sleep: while it does, the production server's backups fail and the timers wait. A
workstation install suspends when nobody uses it, GNOME's login screen too once everyone has logged out. Turn suspend
and hibernation off in `/etc/systemd/sleep.conf.d/10-backup-host.conf`, as the `backup_host` role does. logind then
refuses them whoever asks, and reads the file on each request, so nothing needs a restart:

```ini
[Sleep]
AllowSuspend=no
AllowHibernation=no
```

## Production server

With Ansible, set `server_db_backup_deployments` to the sites that own a database and
`server_db_backup_config_deployments` to sites that only need daily configuration backups. The `backup` tag copies
the repository password and enables the configured timers when a backup host is present in the inventory.
Add the `RESTIC_*` settings to the site's `.env` before enabling its timer.

1. `apt install restic`. It must be 0.17 or later, and `pg_dump --version` must not be older than the database
   server.

2. Copy the password file from the backup host into `/etc/db-backup/` with owner `sworld` and mode `400`,
   and add to `.env` of the deployment that owns the database:

   ```sh
   RESTIC_REPOSITORY=rest:https://sworld:<htpasswd password>@backup.example.ru:8000/sworld/
   RESTIC_PASSWORD_FILE=/etc/db-backup/restic-password
   ```

   With a self-signed certificate, copy it too and add `RESTIC_CACERT=/etc/db-backup/cert.pem`. The `backup` tag
   copies both from the backup host, or from `vault_restic_password` and `vault_restic_cacert` of the vault, which
   a run on the server itself needs.

3. Check that the production server cannot delete. Save a test snapshot and try to forget it. restic exits with 0
   even when the server refuses, so look at the output instead: `forget` must print `403 Forbidden`, and the
   snapshot must still be listed:

   ```sh
   sudo -u sworld sh -c 'export $(grep "^RESTIC_" .env)
     echo test | restic --no-cache backup --stdin --host append-test
     restic --no-cache forget --host append-test latest
     restic --no-cache snapshots --host append-test'
   ```

   If the snapshot is gone, check `--append-only` on the backup host. Remove the test snapshot there:
   `sudo -u restic-rest-server restic forget --prune --host append-test latest`, with the settings of
   `/etc/default/db-backup`.

4. Check which tables are the largest, and add logs that need no backup to `EXCLUDE_DATA_APPS` or
   `EXCLUDE_DATA_TABLES`:

   ```sql
   SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
   WHERE relkind = 'r' ORDER BY pg_total_relation_size(oid) DESC LIMIT 20;
   ```

5. Run `sudo -u sworld .venv/bin/python manage.py backup_db --dry-run`, then the same with `--kind full` instead
   of `--dry-run`. restic warns that it cannot open its cache, the user has no home. The units below give it one.
   The first full run uploads all of `media/`, which can take hours; `--kind media` saves only it, and later runs
   send only the files that changed.

6. Create `/etc/systemd/system/db_backup@.service`:

   ```ini
   [Unit]
   Description=Backup of %i: database, config and media
   Wants=network-online.target
   After=network-online.target

   [Service]
   Type=oneshot
   User=sworld
   Group=sworld
   WorkingDirectory=/www/%i
   CacheDirectory=db_backup
   Environment=RESTIC_CACHE_DIR=%C/db_backup
   ExecStart=/www/%i/.venv/bin/python manage.py backup_db
   Nice=10
   IOSchedulingClass=idle
   ```

   and `/etc/systemd/system/db_backup@.timer`:

   ```ini
   [Unit]
   Description=Hourly backup of %i

   [Timer]
   OnCalendar=hourly
   Persistent=true

   [Install]
   WantedBy=timers.target
   ```

   Enable the timer for the deployment that owns the database: `systemctl enable --now db_backup@www.sewing-world.ru.timer`.
   Do this for only one deployment per database. Another deployment with its own `.env` saves its config daily with
   copies of these units named `db_backup_config@`, with `backup_db --kind config` and `OnCalendar=daily`. Add
   its directory name to `CONFIG_HOSTS` on the backup host.

Failures are logged to `logs/backup.log` and mailed to `ADMINS`. The backup host's `fresh` checks that snapshots
keep coming, and the production server's [health check](#health-check) raises a problem when it fails, when
maintenance stops, or when the backup host doesn't answer.

## Restore

On the backup host, or any machine with restic, jq and the PostgreSQL client tools, take the password from the
password manager. `TMPDIR` needs room for an uncompressed full dump:

```sh
export RESTIC_REPOSITORY=/srv/restic/sworld RESTIC_PASSWORD_FILE=/etc/db-backup/restic-password TMPDIR=/var/tmp
restic snapshots
restic restore latest --tag config --host www.sewing-world.ru --target /var/tmp/config
PGHOST=<new server> PGUSER=<owner> /usr/local/lib/db-backup/restore.sh --host sworld --target sworld
```

`--at '2026-11-10 14:00'` restores an earlier state. The script restores the latest full snapshot and replaces the
rows of the hot tables with the latest hot snapshot after it, and prints the time of each. The hot tables are of the
hot snapshot's time; the catalog (products, prices, stock, categories) and every other table are of the full
snapshot's, up to a day earlier, so changes made to them since are lost. A foreign key fails when a hot row points
at a row missing from the full snapshot, such as a product made after it. The script prints such errors, and that
constraint is not created until the rows are fixed. An extension that only a superuser may create, such as
`pg_stat_statements`, is left out with a notice unless the restoring role is a superuser: enable it as the new
server's administrator, in the hosting's panel or as in [PostgreSql setup](#postgresql-setup). Then point
`DATABASE_URL` of every deployment at the new database and restart uWSGI and Celery.

`--verify`, used by the weekly restore test, drops its target before and after the restore, so the script refuses it
for a target not named `restore_test_...`.

The uploaded files come back from the media snapshot of the same day, under the target directory with their full
path. On a new server the playbook restores the latest one by itself, see [Uploaded files](#uploaded-files).
Otherwise restore them as the service user, or give them to it afterwards:

```sh
restic restore latest --tag media --host www.sewing-world.ru --target /var/tmp/media-restore
rsync -a /var/tmp/media-restore/www/www.sewing-world.ru/media/ /www/www.sewing-world.ru/media/
chown -R sworld:www-data /www/www.sewing-world.ru/media
```

`--include` restores only some files, such as `--include /www/www.sewing-world.ru/media/products/Janome`.

# Periodic maintenance

## Log rotation

The `logrotate` tag installs `/etc/logrotate.d/sewing-world` from the
[application log template](ansible/roles/server/templates/logrotate.j2). Update the template when a uWSGI, Celery
or Django log needs rotation. Debian rotates `/var/log/nginx/*.log` with `/etc/logrotate.d/nginx`. Ansible installs
[`/etc/logrotate.d/nginx-legacy`](ansible/roles/server/files/nginx-legacy.logrotate) for `*_legacy.jsonl`, rotating
those files monthly and keeping 12 rotations. The default application rules are:

```
/www/*/logs/*uwsgi*.log
/www/*/logs/celery*.log
/www/*/logs/django*.log
/www/*/logs/backup.log
/www/*/logs/cdek.log
/www/*/logs/kassa.log
/www/*/logs/ozon.log
/www/*/logs/wb.log
/www/*/logs/ym.log
{
  su sworld adm
  create 640 sworld adm
  copytruncate
  daily
  rotate 7
  compress
  delaycompress
  missingok
  notifempty
}
```

`copytruncate` leaves `create` unused and keeps each file's mode. The logs directory, `sworld:adm` with mode 2750,
keeps the accounts outside `adm` from reading them.

## Docker cleanup

Each frontend deployment removes the older images of the storefront's branch itself, after the new container has
started: it keeps the deployed image and the two newest before it, and Docker refuses to remove an image that a
container uses (production's while stage runs the same branch). A rollback to an older image pulls it again. The sworld
image holds every pre-rendered product page and takes gigabytes once unpacked, so a week of stage deploys used to fill
the disk.

The `docker` tag enables `docker-prune.timer`. It runs daily at midnight server time and removes unused Docker
images and build cache older than seven days. Keep any image you might need to roll back available in the registry.

## Development database syncronization

Simpliest way to sync development database with production is to recreate it.

First:

```sql
DROP DATABASE sworld_dev;
CREATE DATABASE sworld_dev OWNER andrey;
GRANT ALL PRIVILEGES ON DATABASE sworld_dev TO nikolays;
```

Then:

```sh
pg_dump sworld | psql sworld_dev
```

# Monitoring

## Prometheus

Prometheus and node-exporter come from Debian, the other exporters run in Docker, and all of them listen on
127.0.0.1 only. Grafana reads Prometheus, and the nginx site `stats.sewing-world.ru` serves both: Grafana with its
own login, Prometheus at `/prometheus` behind basic auth. The playbook's `prometheus` tag sets up all of this section
as below, its `grafana` tag the configuration of [Grafana](#grafana), and `server_prometheus: false` in `inventory.yml`
skips both and leaves the stats site disabled (its `nginx` tag enables the site).

```sh
apt install prometheus prometheus-node-exporter
```

`/etc/default/prometheus` (the path of the external URL is also the prefix of Prometheus' own URLs):

```sh
ARGS="--web.listen-address=127.0.0.1:9090 --web.external-url=https://stats.sewing-world.ru/prometheus --storage.tsdb.retention.size=20GB"
```

`/etc/default/prometheus-node-exporter`:

```sh
ARGS="--web.listen-address=127.0.0.1:9100"
```

`/etc/prometheus/prometheus.yml` scrapes Prometheus itself on `/prometheus/metrics`, node-exporter, the Django
exporters and those below (`celery` on 9808, `docker` on 9323, `docker_cadvsor` on 9324, `nginx` on 9913, and the
database server's), see [the role's template](ansible/roles/server/templates/prometheus.yml.j2). Prometheus has no
alert rules, and no Alertmanager: the rules are Grafana's, see [Grafana](#grafana). Check a change before reloading:

```sh
promtool check config /etc/prometheus/prometheus.yml
systemctl reload prometheus
```

### Django metrics

Each worker of a uWSGI app exports its metrics on a port of the app's own range (`PROMETHEUS_METRICS_PORTS` of its
ini file, see [UWSGI setup](#uwsgi-setup)). The `django` job finds them in `/etc/prometheus/django_targets.yml`,
which labels each app: `app="production"` for `prod`, as before, and `app="admin"`. Prometheus reads it again when it
changes:

```yaml
- targets: [localhost:9110, localhost:9111, localhost:9112, localhost:9113, localhost:9114, localhost:9115]
  labels:
    app: production
    site: www.sewing-world.ru
- targets: [localhost:9120, localhost:9121]
  labels:
    app: admin
    site: www.sewing-world.ru
```

An app without `PROMETHEUS_METRICS_PORTS` exports nothing, nor do Celery, the [ASGI app](#asgi-setup) and runs with
`DEBUG=True`. A uWSGI app's range must have a port for each of its
processes, which the playbook checks.

### Docker metrics

Docker exports its own metrics, the `docker` job, with `/etc/docker/daemon.json`:

```json
{
    "metrics-addr": "127.0.0.1:9323"
}
```

The playbook owns the whole file. A change of it restarts Docker, and the storefronts start again by their restart
policy.

### cAdvisor (Container Advisor)

Provides container usage metrics to Prometheus.

```sh
docker run \
  --restart=unless-stopped \
  --volume=/:/rootfs:ro \
  --volume=/var/run:/var/run:ro \
  --volume=/sys:/sys:ro \
  --volume=/var/lib/docker/:/var/lib/docker:ro \
  --volume=/dev/disk/:/dev/disk:ro \
  --publish=127.0.0.1:9324:8080 \
  --detach=true \
  --name=cadvisor \
  --privileged \
  --device=/dev/kmsg \
  ghcr.io/google/cadvisor:0.60.6
```

### celery-exporter

Provides celery usage metrics to Prometheus. It uses the host's network to reach Redis on 127.0.0.1, and listens
there too.

```sh
docker run \
  --restart=unless-stopped \
  --detach=true \
  --name=celery-exporter \
  --network="host" \
  danihodovic/celery-exporter:0.12.2 \
  --broker-url=redis://127.0.0.1:6379/0 \
  --broker-transport-option visibility_timeout=691200 \
  --retry-interval=5 \
  --host=127.0.0.1 \
  --port=9808
```

### nginx metrics

[nginx-module-vts](https://github.com/vozlt/nginx-module-vts) counts the requests, response codes, bytes and times
of each nginx site, by the first `server_name` of its server block, and of each upstream: a storefront's container,
a uWSGI or ASGI socket. nginx serves them at `http://127.0.0.1:9913/metrics` to the `nginx` job, which the Nginx
dashboard and the [nginx alert rules](#grafana-alerts) read. The series of a site have its `host` label (`*` sums
them), those of an upstream its `upstream`, the name of its group or the path of its socket. The counters survive a
reload of nginx and start from zero when it restarts. The module's control interface, which resets and deletes
counters, is not served.

Debian has no package of the module, so the `prometheus` tag builds one for the installed nginx. It downloads the
sources of that nginx version and of `server_nginx_vts_version`, checks them against the checksums of
`defaults/main.yml`, compiles the module in a throwaway container of the server's Debian release, so that the server
needs no compiler, and installs it as the package `libnginx-mod-http-vts`. The package enables the module in
`/etc/nginx/modules-enabled`. `/etc/nginx/conf.d/vhost-traffic-status.conf` sets up the counters and the metrics
server. The module is built `--with-compat` against the upstream sources of the same version, with the compiler
options that `nginx -V` shows, which is how a module loads into Debian's nginx.

A reload of nginx loads a module that it hasn't loaded, but keeps the one that it has: the run restarts nginx after
installing a new version of the package, a reload otherwise.

The package depends on the ABI of the nginx it was built for (`nginx-abi-1.26.3-1`), as Debian's own modules do.
So apt, and unattended-upgrades, hold back an upgrade of nginx to another version, which couldn't load the module,
rather than leave nginx unable to start. Security updates of the same version keep the ABI. A new nginx version, of
a new Debian release say, needs the checksum of its sources in `server_nginx_source_sha256`:

```sh
curl -fsSLO https://nginx.org/download/nginx-1.28.0.tar.gz
curl -fsSLO https://nginx.org/download/nginx-1.28.0.tar.gz.asc
gpg --verify nginx-1.28.0.tar.gz.asc   # with the keys of https://nginx.org/en/pgp_keys.html
sha256sum nginx-1.28.0.tar.gz
```

When apt offers to remove `libnginx-mod-http-vts` to upgrade nginx, also delete `conf.d/vhost-traffic-status.conf`,
whose directives nginx refuses without the module, and run the tag after the upgrade. To change the module's version,
set `server_nginx_vts_version` and its `server_nginx_vts_sha256`, that of
`https://github.com/vozlt/nginx-module-vts/archive/refs/tags/<version>.tar.gz`.

### PostgreSQL metrics

PostgreSQL runs on the hosting's own server, and the hosting runs its exporters there: node-exporter and
postgres_exporter, which Prometheus reaches over the private network. `server_prometheus_db_node_exporter` and
`server_prometheus_postgres_exporter` in `inventory.yml` give their `host:port`. The `prometheus` tag adds the first
to the `node` job, beside this server's node-exporter, and scrapes the second as the `postgres` job. Both have the
label `role="database"`. Either may be left out. A PostgreSQL on this server would need only a postgres_exporter of
its own, such as Debian's `prometheus-postgres-exporter` on 127.0.0.1, and no other node-exporter.

The PostgreSQL dashboard gets these panels from postgres_exporter:

- whether PostgreSQL is up;
- connections against the slots that ordinary roles may use;
- sessions by state;
- transactions and rows;
- the longest transaction;
- locks, deadlocks and temporary files;
- database sizes and cache hits.

The database server's CPU, memory, disks and network come from its node-exporter. The Host dashboard also shows that
server: pick its instance under "Host". The Node rules cover it as they do this server. Without the exporters the
dashboard shows no data, and the [PostgreSQL rules](#grafana-alerts) read none, which they take as OK.

## Grafana

Grafana is installed by hand from [its Debian repository](https://grafana.com/docs/grafana/latest/setup-grafana/installation/debian/)
and listens on 127.0.0.1:3000 (`GF_SERVER_HTTP_ADDR` of `server_grafana_settings`, over `http_addr` in
`/etc/grafana/grafana.ini`). The stats site puts the basic auth of
`/etc/nginx/htpasswd` in front of Grafana's own login, as in front of Prometheus. Its users, folders' permissions, silences,
annotations and dashboard history live in its own database, `/var/lib/grafana/grafana.db`. Its configuration is
provisioned from files, which the playbook's `grafana` tag installs from the role's
[files/grafana](ansible/roles/server/files/grafana): the Prometheus data source, the dashboards, the alert rules,
contact points, notification policies, mute timings and the message template. Grafana reads them when it starts, the
dashboards also every few seconds, and refuses to save them from its pages, so change the files and run the tag.
Grafana serves nothing while a provisioning file is wrong: the run then fails waiting for it, and
`journalctl -u grafana-server` tells what it refused.

The playbook also gives Grafana's unit a drop-in, `grafana-server.service.d/provisioning.conf`, with the environment
below and settings over `grafana.ini` (`server_grafana_settings`): mail through the server's Exim, from
`server_grafana_mail_from` or else the address of `DEFAULT_FROM_EMAIL` in the backend's `.env`.

- A dashboard is a [v2 resource](https://grafana.com/docs/grafana/latest/observability-as-code/schema-v2/) in JSON,
  the only format the file provider reads. To change one, edit it in Grafana, then Export → Export as code, V2
  resource, JSON, and keep its name, spec and identity:

  ```sh
  jq '{apiVersion, kind, metadata: {name: .metadata.name}, spec}' export.json > files/grafana/dashboards/host.json
  ```

  The run deletes the dashboards whose file is gone, and Grafana with them. A rule's `__dashboardUid__` and
  `__panelId__` annotations name its graph, which its message links to. The Host dashboard keeps the overview and the
  main CPU, memory, network and disk rows of the community node-exporter dashboard.
- Alerting → Export gives the rules, contact points, policies and mute timings as provisioning files. Grafana replaces
  `$NAME` with its environment only in contact points: elsewhere a `$` stays as written, so rules use `$labels` and
  `$values`, not the `$$labels` that an export writes. Summaries and the template are Telegram's HTML: write `&lt;`
  and `&amp;` for a bare `<` and `&`.
- The contact points read their secrets from Grafana's environment, `/etc/grafana/provisioning.env`, which the run
  writes from `vault_grafana_env` of the vault (`ansible-vault edit group_vars/production/secrets.yml`, a top-level
  key beside `vault_backend_files`). The run stops when one of the four is missing. Quote the values, so that YAML
  keeps the chat id a string:

  ```yaml
  vault_grafana_env:
    # The bot of the "Thsm Adm Channel" contact point, which posts the alerts about the backend itself. The staff
    # bot, TELEGRAM_BOT_TOKEN of the backend's .env, will do: it posts the webhook's alerts to the same channel.
    GRAFANA_BOT_TOKEN: "123456:..."
    # The alerts channel, as for TELEGRAM_ALERTS_CHAT of the backend's .env
    GRAFANA_ALERTS_CHAT: "-100..."
    # The token of the "Sewing World API" webhook, the same as GRAFANA_WEBHOOK_TOKEN of the backend's .env; the run
    # checks that they match
    GRAFANA_WEBHOOK_TOKEN: "..."
    # Where the alerts about the backend itself are mailed besides Telegram
    GRAFANA_ADMIN_EMAIL: "..."
  ```

Taking over objects made by hand keeps their uids: a provisioned object replaces the one with its uid (the data
source the one with its name). One made by hand that the files don't have stays, editable, until deleted in Grafana.

### Grafana alerts

Grafana posts its alerts to the alerts channel in Telegram through the backend, not by its own Telegram contact point:
that one drops a notification it fails to post within a few attempts, and Telegram is not always reachable from the
server. Its webhook contact point, "Sewing World API", calls `https://www.sewing-world.ru/integrations/grafana/`,
which queues the message for the Celery task `shop.tasks.notify_alerts`. That task posts it by the staff bot to
`TELEGRAM_ALERTS_CHAT` and retries a failed post with backoff, as for the staff channel, for up to six hours. An alert
posted more than two minutes after Grafana sent it starts with the time it came, since a later one, its resolution
say, may have overtaken it. The same task posts the server errors that the admin's "Ошибки" records: a new one, and
one that repeats `sw_error_daily_threshold` times in a day (constance, 50 by default, 0 for none), once that day.

`.env` (the vault's `vault_backend_files`) has the channel and the webhook's token, which any long random string will do
for (`openssl rand -hex 32`); `vault_grafana_env` has the same token:

```sh
TELEGRAM_ALERTS_CHAT=-100...
GRAFANA_WEBHOOK_TOKEN=...
```

Add the bot to the channel as an administrator allowed to post. The message is the `telegram.message` template, posted
as Telegram's HTML; one that Telegram refuses anyway is posted again as plain text, without the tags. The webhook
answers 204 once the alert is queued, 403 to a wrong or unset token, and 503 when the channel is unset or Redis is
down, which makes Grafana try again for a few minutes. Deploy the backend before a notification policy routes alerts
to the webhook.

The webhook still queues alerts while PostgreSQL refuses connections: Celery logs the failure of the task's database
row and publishes the task anyway. `notify_alerts` doesn't record its start (`task_track_started`), which would fail
before the post. When the database server doesn't answer at all, each connection attempt waits for the TCP timeout
(`DATABASES` sets no `connect_timeout`), longer than Grafana waits.

The alerts that tell the backend itself is down can't reach the channel this way: the rules about Celery, Django and
the database's outage name Grafana's own contact point "Thsm Adm Channel", which posts to the channel and mails
`GRAFANA_ADMIN_EMAIL`, and skip the notification policies. Celery and Redis are also watched by `check_health`
outside Celery (see [Health check](#health-check)).

The nginx rules read the [nginx metrics](#nginx-metrics) of each site with some traffic, so that a quiet site raises
nothing. "Site 5xx responses" warns when over 5% of a site's responses are 5xx errors for 10 minutes, a storefront's
outage page included, and "Site unavailable" when over half are for 3 minutes, stage excepted. Neither reads the
catch-all server `_` or `next_image_misses`, the internal hop of image misses in `nginx.conf`, whose errors the
storefront's own server counts too. "Site unavailable" names "Thsm Adm Channel" as the rules about Django do, since
the backend's webhook may be what is down. "Slow upstream" warns when the slowest 5% of the answers of a storefront or
the API take over 5 seconds for 10 minutes; the admin's sockets, whose exports and instant notices take long, are left
out.

The PostgreSQL rules read the [database server's exporters](#postgresql-metrics):

- "Database down" alerts after a minute in which postgres_exporter can't reach PostgreSQL (`pg_up`), or no exporter
  of the database server answers.
- "Database connections running out" alerts when over 90% of the slots that ordinary roles may use are taken.
  `check_health` raises its problem at 80%, but can't connect at 100%.
- "Transaction left open" warns when a session has kept a transaction idle for 5 minutes. Its locks make the
  backend's queries wait and give up after `lock_timeout`.
- "Deadlocks" warns when PostgreSQL broke a deadlock in the past 10 minutes.
- "Database restarted", a notice, fires for 15 minutes after PostgreSQL started.

The first two name "Thsm Adm Channel", since the backend can't work without the database.

The policies send an alert that keeps firing again every four hours. The mute timings, in Moscow time, hold back
warnings from 23:30 to 08:00 and notices from 18:00 to 09:00. "Exporter down" tells when Prometheus can't scrape an
exporter other than Django's, whose rules then see nothing.

Nothing in Grafana notices that Grafana or Prometheus stopped, so its "Watchdog" rule always fires, reading
Prometheus, and its contact point "Grafana watchdog" beats every five minutes at
`https://www.sewing-world.ru/integrations/grafana/watchdog/`, with the same token, which posts nothing. Once the first
beat came, `check_health` raises a problem when none came for 15 minutes, "оповещения Grafana" in the admin's system
indicator, and tells when they come again.
