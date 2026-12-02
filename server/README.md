# ub-lab relay —— 自己架一个 Lab. 谱面取源

中继负责向 Konami 获取并缓存 jubeat Lab. 谱面。公开下载服务先读取 Konami 的公开详情页，再通过本机中继取谱面。Konami 账号和私有中继密钥保存在服务器上。

## 为什么值得这么干

- **令牌不外流**：发布出去的程序里没有任何凭据，换号也不用重新打包。
- **一张谱面只向 Konami 取一次**：之后走服务器本地缓存，第二个人拿是毫秒级。
- **出口在日本**：客户端在哪都能用，不必关心自己能不能连 Konami。
- **统一排队与限速**：服务器串行处理上游请求。

## 目录

| 文件 | 作用 |
| --- | --- |
| `ublab_relay.py` | 服务本体：`/health`、`/chart/<8位ID>`、`/ranking/<music_id>` |
| `ublab_public.py` | 公开服务：`/health`、`/chart/<8位ID>`，在 `127.0.0.1:8100` 监听 |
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

把 `ublab_public.py` 放到同一目录，并作为独立服务运行，例如复制上述 systemd 单元为 `ublab-public.service`，将 `ExecStart` 改为 `/usr/bin/python3 /home/ubuntu/ublab/ublab_public.py`。内网中继继续使用 `127.0.0.1:8099` 和已有的 `api_key`。

在已有 HTTPS 站点配置公开路由：

```caddyfile
relay.example.com {
    handle_path /ub-lab/* {
        reverse_proxy 127.0.0.1:8100
    }
}
```

`handle_path` 会剥掉 `/ub-lab` 前缀，公开中继地址为 `https://relay.example.com/ub-lab`。

## 验证

```bash
curl -fsS https://relay.example.com/ub-lab/health
curl -fsS https://relay.example.com/ub-lab/chart/12600490
```

## 客户端配置

发布版预设了公开 HTTPS 下载地址。自建时可设置 `UB_LAB_PUBLIC_RELAY_URL`。需要使用私有中继的环境仍可同时设置 `UB_LAB_RELAY_URL` 和 `UB_LAB_RELAY_KEY`。

## 状态码约定（客户端依赖这个）

| 码 | 含义 | 客户端行为 |
| --- | --- | --- |
| 200 | 取到了（`cached` 表示是否命中缓存） | 使用 |
| 403 | `X-Ub-Key` 不对 | 回落直连 |
| 404 | 服务器问过 Konami，Konami 说这张取不到 | **直接报错，不再重试** |
| 429 | 公开中继正在处理另一个尚未缓存的谱面 | 提示稍后重试 |
| 502 | 服务器内部异常 | 回落直连 |

把 404 和 502 分开是有意的：谱面被作者删掉时，用户应该看到 Konami 的原话，
而不是一句误导人的"服务器连不上"。
