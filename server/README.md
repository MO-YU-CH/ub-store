# ub-lab relay —— 自己架一个 Lab. 谱面取源

中继负责向 Konami 获取并缓存 jubeat Lab. 谱面。Konami 账号保存在服务器上，客户端使用本机配置的中继密钥连接。

## 为什么值得这么干

- **令牌不外流**：发布出去的程序里没有任何凭据，换号也不用重新打包。
- **一张谱面只向 Konami 取一次**：之后走服务器本地缓存，第二个人拿是毫秒级。
- **出口在日本**：客户端在哪都能用，不必关心自己能不能连 Konami。
- **统一排队与限速**：服务器串行处理上游请求。

## 目录

| 文件 | 作用 |
| --- | --- |
| `ublab_relay.py` | 服务本体：`/health`、`/chart/<8位ID>`、`/ranking/<music_id>` |
| `secrets.example.json` | 配置模板，复制成 `secrets.json` 后填真值（**不要提交 `secrets.json`**） |

## 部署

假设目录 `/home/ubuntu/ublab`：

```bash
mkdir -p ~/ublab/cache && chmod 700 ~/ublab
cp ublab_relay.py ~/ublab/server.py
cp secrets.example.json ~/ublab/secrets.json
chmod 600 ~/ublab/secrets.json      # 里面有令牌
# 填好 token / device_id / api_key 后启动：
sudo tee /etc/systemd/system/ublab-relay.service >/dev/null <<'UNIT'
[Unit]
Description=ub-lab relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/ublab
ExecStart=/usr/bin/python3 /home/ubuntu/ublab/server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now ublab-relay
```

监听地址使用 `127.0.0.1`。对外访问可通过 Caddy 或 nginx 提供 HTTPS 反向代理，例如：

```caddyfile
relay.example.com {
    handle_path /lab/* {
        reverse_proxy 127.0.0.1:8099
    }
}
```

`handle_path` 会剥掉 `/lab` 前缀，中继地址为 `https://relay.example.com/lab`。

## 验证

```bash
curl -fsS https://relay.example.com/lab/health
```

## 客户端配置

在客户端进程的环境中设置 `UB_LAB_RELAY_URL` 和 `UB_LAB_RELAY_KEY`。URL 使用 HTTPS，密钥由中继管理员提供，与服务端 `secrets.json` 的 `api_key` 一致。客户端在这两项配置齐备时才启用中继。使用自填 Lab. 账号也可以直连。

## 状态码约定（客户端依赖这个）

| 码 | 含义 | 客户端行为 |
| --- | --- | --- |
| 200 | 取到了（`cached` 表示是否命中缓存） | 使用 |
| 403 | `X-Ub-Key` 不对 | 回落直连 |
| 404 | 服务器问过 Konami，Konami 说这张取不到 | **直接报错，不再重试** |
| 502 | 服务器内部异常 | 回落直连 |

把 404 和 502 分开是有意的：谱面被作者删掉时，用户应该看到 Konami 的原话，
而不是一句误导人的"服务器连不上"。
