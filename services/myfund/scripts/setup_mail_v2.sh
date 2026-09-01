#!/bin/bash
# myfund.work 邮件服务器安装 v2：apt 分批，snappymail 单独手动部署
export PATH=/usr/sbin:/sbin:$PATH
set -e
LOG=/tmp/mail-setup2.log
exec > >(tee -a "$LOG") 2>&1

export DEBIAN_FRONTEND=noninteractive

echo "==== [1/8] apt update ===="
apt-get update -qq

echo "==== [2/8] 安装核心包（分批，避免单个包缺失中断）===="
apt-get install -y -qq postfix 2>&1 | tail -1
apt-get install -y -qq dovecot-imapd dovecot-lmtpd 2>&1 | tail -1
apt-get install -y -qq opendkim opendkim-tools 2>&1 | tail -1
apt-get install -y -qq rspamd 2>&1 | tail -1 || echo "rspamd 源缺失，稍后处理"

# Webmail 依赖：php-fpm + nginx（snappymail 是 PHP 应用，手动部署）
apt-get install -y -qq php8.3-fpm php8.3-mbstring php8.3-xml php8.3-curl php8.3-zip php8.3-gd unzip 2>&1 | tail -1 || \
apt-get install -y -qq php-fpm php-mbstring php-xml php-curl php-zip php-gd unzip 2>&1 | tail -1

echo "==== 已安装包检查 ===="
for p in postfix dovecot opendkim rspamd; do
  dpkg -l "$p" 2>/dev/null | grep -q ^ii && echo "$p OK" || echo "$p MISSING"
done

echo "==== [3/8] 配置 Postfix ===="
postconf -e "myhostname = mail.myfund.work"
postconf -e "mydomain = myfund.work"
postconf -e "myorigin = \$mydomain"
postconf -e "mydestination = localhost, localhost.localdomain"
postconf -e "virtual_mailbox_domains = myfund.work"
postconf -e "virtual_mailbox_base = /var/vmail"
postconf -e "virtual_mailbox_maps = hash:/etc/postfix/vmailbox"
postconf -e "virtual_minimum_uid = 1000"
postconf -e "virtual_uid_maps = static:5000"
postconf -e "virtual_gid_maps = static:5000"
postconf -e "smtpd_sasl_type = dovecot"
postconf -e "smtpd_sasl_path = private/auth"
postconf -e "smtpd_sasl_auth_enable = yes"
postconf -e "smtpd_recipient_restrictions = permit_sasl_authenticated, permit_mynetworks, reject_unauth_destination"
postconf -e "smtpd_relay_restrictions = permit_sasl_authenticated, permit_mynetworks, reject_unauth_destination"
postconf -e "smtpd_tls_cert_file = /etc/letsencrypt/live/myfund.work/fullchain.pem"
postconf -e "smtpd_tls_key_file = /etc/letsencrypt/live/myfund.work/privkey.pem"
postconf -e "smtpd_tls_security_level = may"
postconf -e "smtp_tls_security_level = may"
postconf -e "smtpd_tls_protocols = !SSLv2, !SSLv3"
postconf -e "message_size_limit = 25600000"
postconf -e "smtpd_client_connection_rate_limit = 20"

# 若证书不存在则用自签占位（后续 caddy 证书更新后重启生效）
if [ ! -f /etc/letsencrypt/live/myfund.work/fullchain.pem ]; then
  echo "证书不存在，先生成自签占位"
  mkdir -p /etc/letsencrypt/live/myfund.work
  openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
    -keyout /etc/letsencrypt/live/myfund.work/privkey.pem \
    -out /etc/letsencrypt/live/myfund.work/fullchain.pem \
    -subj "/CN=mail.myfund.work" 2>/dev/null
fi

touch /etc/postfix/vmailbox
postmap /etc/postfix/vmailbox

echo "==== [4/8] 配置 Dovecot ===="
groupadd -g 5000 vmail 2>/dev/null || true
useradd -g 5000 -u 5000 vmail -d /var/vmail -s /sbin/nologin 2>/dev/null || true
mkdir -p /var/vmail
chown -R vmail:vmail /var/vmail

cat > /etc/dovecot/dovecot.conf <<'EOF'
protocols = imap lmtp
listen = *
log_timestamp = "%Y-%m-%d %H:%M:%S "

passdb {
  driver = passwd-file
  args = /etc/dovecot/users
}

userdb {
  driver = static
  args = uid=5000 gid=5000 home=/var/vmail/%d/%n
}

service auth {
  unix_listener /var/spool/postfix/private/auth {
    mode = 0660
    user = postfix
    group = postfix
  }
}

mail_location = maildir:/var/vmail/%d/%n/Maildir
mail_privileged_group = mail

ssl = required
ssl_cert = </etc/letsencrypt/live/myfund.work/fullchain.pem
ssl_key = </etc/letsencrypt/live/myfund.work/privkey.pem
ssl_min_protocol = TLSv1.2

namespace inbox {
  inbox = yes
  mailbox Drafts { special_use = \Drafts }
  mailbox Junk { special_use = \Junk }
  mailbox Trash { special_use = \Trash }
  mailbox Sent { special_use = \Sent }
}

service lmtp {
  unix_listener /var/spool/postfix/private/dovecot-lmtp {
    mode = 0600
    user = postfix
    group = postfix
  }
}
EOF

mkdir -p /var/spool/postfix/private
chown -R postfix:postfix /var/spool/postfix/private

echo "==== [5/8] 配置 OpenDKIM ===="
mkdir -p /etc/opendkim/keys/myfund.work
cat > /etc/opendkim.conf <<'EOF'
Syslog                  yes
UMask                   007
Canonicalization        relaxed/relaxed
Mode                    sv
SubDomains              no
AutoRestart             yes
AutoRestartRate         10/1M
Background              yes
DNSTimeout              5
SignatureAlgorithm      rsa-sha256
Socket                  inet:8891@localhost
PidFile                 /run/opendkim/opendkim.pid
UserID                  opendkim
KeyTable                /etc/opendkim/key.table
SigningTable            refile:/etc/opendkim/signing.table
InternalHosts           /etc/opendkim/trusted.hosts
EOF
cat > /etc/opendkim/key.table <<'EOF'
myfund.work myfund.work:mail:/etc/opendkim/keys/myfund.work/mail.private
EOF
cat > /etc/opendkim/signing.table <<'EOF'
*@myfund.work myfund.work
EOF
cat > /etc/opendkim/trusted.hosts <<'EOF'
127.0.0.1
localhost
*.myfund.work
EOF
cd /etc/opendkim/keys/myfund.work
opendkim-genkey -s mail -d myfund.work
chown -R opendkim:opendkim /etc/opendkim
chmod -R 640 /etc/opendkim/keys

echo "==== DKIM 公钥（DNS TXT 记录用）===="
cat /etc/opendkim/keys/myfund.work/mail.txt

echo "==== [6/8] 配置 Rspamd（milter 9900）===="
mkdir -p /etc/rspamd/local.d
cat > /etc/rspamd/local.d/worker-proxy.inc <<'EOF'
bind_socket = "*:9900";
milter = yes;
timeout = 120s;
upstream "local" {
  default = yes;
  self_scan = yes;
}
EOF
postconf -e "smtpd_milters = inet:localhost:8891, inet:localhost:9900"
postconf -e "non_smtpd_milters = inet:localhost:8891, inet:localhost:9900"

echo "==== [7/8] 启动服务 ===="
systemctl enable postfix dovecot opendkim rspamd 2>&1 | tail -1
systemctl restart postfix dovecot opendkim rspamd 2>&1 | tail -2
sleep 3
for s in postfix dovecot opendkim rspamd; do
  printf "%-10s %s\n" "$s" "$(systemctl is-active $s)"
done

echo "==== [8/8] 完成 ===="
echo "核心组件安装完成。待办：Webmail 部署、创建用户、DNS 记录、中继配置。"
