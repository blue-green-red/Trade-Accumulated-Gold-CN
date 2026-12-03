# HTTPS 域名部署与续期

[返回 README](../README.md) · [Linux 指南](linux.md) · [公众页面](public-site.md)

## 部署前核对

仓库模板按 `gold.goalgoal.fun`、后端 `127.0.0.1:18080` 和 Let's Encrypt 证书路径编写。用于其他域名时，应同步修改 `server_name`、Host 校验、重定向、证书路径与续期钩子的域名判断；不要只改 DNS。

域名 A 记录应指向自己的服务器，安全组与主机防火墙放行 80、443。后端保持回环监听，设置合格的 `GOLD_WEB_PASSWORD`。私人根路径和账户 API 需要认证，`/public/` 为匿名公众页；HTTPS 不改变两者的访问边界。

先检查端口实际占用：

```bash
sudo ss -ltnp '( sport = :80 or sport = :443 or sport = :18080 )'
```

80 已被现有 Nginx 或其他服务使用时采用共存方案。`nginx.service` inactive 并不证明端口空闲。模板使用独立 `gold-https.service`、`/etc/nginx/gold.conf` 和独立 PID，不自动载入其他站点。

## 独立部署

适用于 80、443 均无其他服务占用的机器。先完成 Linux 后端部署，确认 18080 正常。以下仍以模板域名为例；证书联系邮箱应换成自己的有效邮箱。

```bash
sudo apt-get install -y nginx certbot
```

若安装 nginx 后其默认服务自动占用了 80，先确认该实例确实是新装、没有其他站点，再停止该实例，或改用下节共存方案，不盲目抢占端口。确认 80、443 空闲后继续：

```bash
sudo install -d -m 755 /var/lib/gold-acme/.well-known/acme-challenge
sudo install -m 644 deploy/gold-https-http.conf /etc/nginx/gold.conf
sudo install -m 644 deploy/gold-https.service /etc/systemd/system/gold-https.service
sudo nginx -t -c /etc/nginx/gold.conf
sudo systemctl daemon-reload
sudo systemctl enable --now gold-https
```

```bash
sudo certbot certonly --webroot -w /var/lib/gold-acme \
  -d gold.goalgoal.fun --cert-name gold.goalgoal.fun \
  --key-type ecdsa --agree-tos --email YOUR_EMAIL
sudo install -d -m 755 /etc/nginx/gold-http.d
sudo install -m 644 deploy/gold-https-http-site.conf /etc/nginx/gold-http.d/gold.conf
sudo install -m 644 deploy/gold-https.conf /etc/nginx/gold.conf
sudo nginx -t -c /etc/nginx/gold.conf
sudo systemctl reload gold-https
```

`YOUR_EMAIL` 必须替换。任何一步失败先排查，不继续切换配置；HTTPS 模板要求证书已存在。

## 与现有 Nginx 共存

保留现有站点，只把 [HTTP 站点配置](../deploy/gold-https-http-site.conf) 加入实际持有 80 的 Nginx 配置，提供该域名跳转和 ACME 路由。常见 Debian 布局可以安装到 `sites-available/gold-http` 并链接至 `sites-enabled/`，前提是现有实例实际加载这些目录。

验证现有实例配置并平滑 reload 后，经它的 webroot 路径申请证书。随后安装 TLS 模板与 `gold-https.service`，使独立实例只监听 443。此模式下 `/etc/nginx/gold-http.d/` 不加载 HTTP 站点，避免两个实例同时绑定 80。

不要执行独立部署中的 HTTP bootstrap 启动步骤。若 443 也已占用，应把 TLS 站点整合到现有实例并调整续期 reload 目标，不能再启动竞争同端口的服务。

## 续期与验证

独立 TLS 服务配置完成后安装钩子：

```bash
sudo install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
sudo install -m 755 deploy/gold-https-renew-hook.sh /etc/letsencrypt/renewal-hooks/deploy/gold-https-reload
sudo systemctl enable --now certbot.timer
sudo certbot renew --cert-name gold.goalgoal.fun --dry-run --no-random-sleep-on-renew
```

续期钩子只针对指定域名，先验证配置再 reload。80 和 `/.well-known/acme-challenge/` 路径须长期可用，不能被看板密码拦截。证书实际有效期以服务器当前证书为准，不在文档写死某次签发日期。

验收：

- HTTP 能跳转 HTTPS，保留路径与查询参数；ACME 路径可从外部读取。
- HTTPS 证书链、域名匹配正常。
- 未登录私人看板返回认证要求，正确登录后可访问。
- `/public/` 与公共 API 匿名可读，私人账户 API 仍受保护。
- 修改代理前已有的其他站点和服务保持可用。

日志与状态：

```bash
systemctl status gold-https certbot.timer --no-pager
journalctl -u gold-https -u certbot.service -n 60 --no-pager
sudo nginx -t -c /etc/nginx/gold.conf
```

修改仓库模板后，需要重新安装到实际配置位置、验证并 reload，服务不会自动读取仓库改动。私钥仅保存在服务器证书目录，不提交仓库或提供给模型。
