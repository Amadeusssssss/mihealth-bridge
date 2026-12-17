# mihealth-bridge

轻量级、零第三方依赖（纯 Python 3.12 标准库）的自托管桥接服务，定时从小米运动健康云（`hlth.io.mi.com`）拉取体脂秤、手表与手环数据，完成：

1. **本地永久归档（SQLite）**：保存身体成分（体重、体脂率、骨骼肌、内脏脂肪、水分、基础代谢、分段肌脂等）、睡眠分期与日常心率步数至 `/data/mihealth.db`，自动多设备去重并保留原始 JSON。
2. **Home Assistant 摘要导出**：原子更新 `/ha_config/mihealth_summary.json`，配合 HA `command_line` 传感器即可在仪表盘展示身体成分与睡眠恢复数据。
3. **openGym 自动体重同步**：检测到新称重记录时，通过 openGym 原生 Scoped API（`GET/PUT /api/token/data`）幂等写回当日体重。

## 快速开始

### 1. 准备 `docker-compose.yml`

参考仓库中的 `docker-compose.example.yml`：

```yaml
services:
  mihealth-bridge:
    build: .
    image: mihealth-bridge:local
    container_name: mihealth-bridge
    restart: unless-stopped
    ports:
      - "8125:8125"
    environment:
      - TZ=Asia/Shanghai
      - SYNC_INTERVAL_MINUTES=30
      - INITIAL_SYNC_DAYS=90
      - OPENGYM_URL=http://your-opengym-host:8080
      - OPENGYM_API_TOKEN=your-scoped-token
    volumes:
      - ./data:/data
      - /path/to/homeassistant/config:/ha_config
```

### 2. 登录小米账号

容器启动后访问 `http://<NAS_IP>:8125`：
- **推荐**：点击「生成登录二维码」，使用手机扫码确认即可自动获取 `sid=miothealth` 所需凭据并持久化到 `/data/auth.json`（权限 `0600`）。
- **兜底**：在页面折叠区直接填写小米账号 `userId` 与 `passToken`。

### 3. Home Assistant `command_line` 传感器示例

```yaml
command_line:
  - sensor:
      name: mihealth_weight
      unique_id: mihealth_weight
      command: "cat /config/mihealth_summary.json"
      scan_interval: 300
      unit_of_measurement: "kg"
      state_class: measurement
      value_template: "{{ value_json.weight_kg }}"
      json_attributes:
        - body_fat_pct
        - muscle_kg
        - visceral_fat
        - water_pct
        - bmr_kcal
        - weight_measured_at
        - recent_weights
        - updated_at
```

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `8125` | 内置 Web 控制台端口 |
| `DATA_DIR` | `/data` | `auth.json` 与 `mihealth.db` 存储目录 |
| `HA_CONFIG_DIR` | `/ha_config` | `mihealth_summary.json` 输出目录 |
| `XIAOMI_REGION` | `cn` | 小米账号区域（国行 `cn`） |
| `SYNC_INTERVAL_MINUTES` | `30` | 自动同步间隔（分钟） |
| `INITIAL_SYNC_DAYS` | `90` | 首次无数据时回溯天数 |
| `INCREMENTAL_SYNC_DAYS` | `7` | 日常增量同步天数 |
| `OPENGYM_URL` | 空 | openGym 服务地址（留空则不启用） |
| `OPENGYM_API_TOKEN` | 空 | openGym Scoped API Token（需 `bodyweight` 写权限） |
| `OPENGYM_SYNC_DAYS` | `30` | 同步最近多少天的每日体重到 openGym |
