#!/bin/bash
# myfund.work 自建邮件服务器安装脚本（Postfix+Dovecot+OpenDKIM+Rspamd+Snappymail）
set -e
LOG=/tmp/mail-setup.log
exec > >(tee -a "$LOG") 2>&1

echo "==== [1/7] 安装软件包 ===="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq postfix postfix-mysql dovecot-imapd dovecot-lmtpd \
  opendkim opendkim-tools rspamd snappymail 2>&1 | tail -2 || apt-get install -y -qq postfix dovecot-imapd dovecot-lmtpd opendkim opendkim-tools rspamd 2>&1 | tail -2

# Snappymail 可能不在 Ubuntu 24.04 官方源，改为手动部署（PHP 应用）
if ! dpkg -l snappymail 2>/dev/null | grep -q ii; then
  echo "snappymail 不在官方源，稍后手动部署"
fi

echo "==== [2/7] 配置 Postfix ===="
# 主配置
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
postconf -e "smtpd_tls_auth_only = no"
postconf -e "smtpd_tls_protocols = !SSLv2, !SSLv3"
# DKIM 集成
postconf -e "milter_default_action = accept"
postconf -e "milter_protocol = 6"
postconf -e "smtpd_milters = inet:localhost:8891"
postconf -e "non_smtpd_milters = inet:localhost:8891"
# 大小限制
postconf -e "message_size_limit = 25600000"
# 频率限制
postconf -e "smtpd_client_connection_rate_limit = 20"

# 虚拟用户表
mkdir -p /etc/postfix
cat > /etc/postfix/vmailbox <<'EOF'
EOF
touch /etc/postfix/vmailbox
postmap /etc/postfix/vmailbox

echo "==== [3/7] 配置 Dovecot ===="
mkdir -p /var/vmail
groupadd -g 5000 vmail 2>/dev/null || true
useradd -g 5000 -u 5000 vmail -d /var/vmail -s /sbin/nologin 2>/dev/null || true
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
  mailbox Spam { special_use = \Junk }
}

service lmtp {
  unix_listener /var/spool/postfix/private/dovecot-lmtp {
    mode = 0600
    user = postfix
    group = postfix
  }
}

protocol lmtp {
  mail_plugins = sieve
}
EOF

# LMTP socket 给 postfix
mkdir -p /var/spool/postfix/private
chown -R postfix:postfix /var/spool/postfix/private

cat > /etc/dovecot/conf.d/10-mail.conf <<'EOF'
mail_location = maildir:/var/vmail/%d/%n/Maildir
namespace inbox {
  inbox = yes
}
EOF

echo "==== [4/7] 配置 OpenDKIM ===="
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
TrustAnchorFile         /usr/share/dns/root.key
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
echo "==== DKIM 公钥（用于 DNS TXT 记录）===="
cat /etc/opendkim/keys/myfund.work/mail.txt

echo "==== [5/7] 配置 Rspamd ===="
mkdir -p /etc/rspamd/local.d
cat > /etc/rspamd/local.d/milter_headers.conf <<'EOF'
use = ["x-spam-level", "authentication-results"];
EOF
cat > /etc/rspamd/local.d/worker-normal.inc <<'EOF'
bind_socket = "*:10024";
EOF
# postfix 集成 rspamd（milter 方式，opendkim 已占 8891，rspamd 用 proxy milter 9900）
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

echo "==== [6/7] 启动服务 ===="
systemctl enable postfix dovecot opendkim rspamd 2>&1 | tail -1
systemctl restart postfix dovecot opendkim rspamd
sleep 3
echo "--- 服务状态 ---"
for s in postfix dovecot opendkim rspamd; do
  printf "%-10s %s\n" "$s" "$(systemctl is-active $s)"
done

echo "==== [7/7] 完成 ===="
echo "安装完成。下一步：创建用户、配置 DNS、部署 Webmail。"
