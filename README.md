# 千鸟物联摄像头 · Home Assistant 本地直连集成

通过 PPCS 局域网直连协议接入使用「千鸟物联 / V360 Pro / CloudBirds」App 的双镜头云台摄像头。

**完全自包含**：不依赖外部守护进程、Docker 容器、桥接 App 或云端上传；仅使用 Python 标准库与 Home Assistant 内置的 PyAV、Pillow、ffmpeg。

## 功能

- **实时画面**：原生 HEVC 双镜头合成画面，PyAV 解码输出 JPEG；支持边看边转，不中断视频流
- **按住持续云台**：8 方向 + 停止；专用面板 `qianniao-ptz-card` 同屏显示画面和方向盘，按住调用 `ptz_start` / 松开调用 `ptz_stop`
- **WebDAV 实时备份**：原始 HEVC 包无重编码封装为短 MP4 上传，支持运行时开关、立即上传、保留天数与自签名证书选项
- **连续回放与拖动时间轴**：面板内置 `qianniao-backup-player`，按日期列出 WebDAV 片段，支持拖动滑块定位任意时刻、跨片段连续播放、倍速与 HTTP Range 拖动缓冲；浏览器不支持 HEVC 时可勾选 H.264 兼容转码。回放接口由 HA 认证，凭据不进入前端
- **原 App 控制项**：
  - 移动侦测开关、侦测灵敏度（高 / 中 / 低 / 关闭）
  - 联动扬声器报警开关
  - 人形监测开关
  - 运动跟踪、联动跟踪开关
  - 灯光设置（智能夜视 / 全彩夜视 / 黑白夜视 / 黑白低亮 / 关闭）
  - 报警音（关闭 / 提示音 1–3）、报警间隔（HA 侧节流秒数）
  - 设备音量（0–100）、对讲模式（扬声器通话通道）、画面翻转
- **TF 卡录像回放**：查询有录像的日期、按日查询事件、开始回放 / 暂停 / 停止并恢复直播
- 会话保活与断线自动重连；单设备整合全部实体

## 初始化设置引导

添加集成后按向导分步完成：

1. **选择初始化方式**：自动扫描局域网（推荐）或手动填写。
2. **获取 IP / DID**：自动扫描通过 UDP `32108` 广播发现摄像头，直接列出 IP 与 DID；手动方式可在「千鸟物联」App 设备信息页或路由器 DHCP 列表查看，DID 可留空由登录校验自动读取。
3. **获取设备密码**：填写「设备配对密码」（不是 App 登录密码），向导会立刻通过 PPCS 登录校验；如忘记可在 App 中重新配网获取，不必复位摄像头。
4. **WebDAV 备份（可选）**：填写地址、账号、密码、远端目录、片段时长与保留天数，向导会测试连接。
5. 所有凭据仅保存在本地 HA config，不进入代码仓库。

## 安装

将 `custom_components/qianniao_cam` 复制到 HA 配置目录 `<HA_CONFIG>/custom_components/`，重启 HA 后从「设置 → 设备与服务 → 添加集成」搜索「千鸟物联摄像头」。

专用面板资源会自动注册在 `/qianniao_ptz_card.js`，在 Lovelace 中通过「手动配置」加入：

```yaml
type: custom:qianniao-ptz-card
```

也可单独添加连续回放卡片（支持切换千鸟 / 门锁两路备份）：

```yaml
type: custom:qianniao-backup-player
```

## 主要服务

- `qianniao_cam.ptz` / `ptz_start` / `ptz_stop` — 云台控制
- `qianniao_cam.backup_now` — 立即上传当前备份片段
- `qianniao_cam.refresh_settings` / `set_settings` — 读取 / 设置设备参数
- `qianniao_cam.playback_days` / `playback_events` / `playback_today` / `playback_start` / `playback_stop` — TF 卡回放

## 隐私说明

本仓库不包含任何真实设备 IP、DID、设备密码、账号 ID、令牌、WebDAV 凭据或抓包数据；所有敏感信息均由用户在本地 HA 配置中填写。

## 协议参考

- PPCS LAN 直连：UDP `32108` 广播发现 → `0x41` 响应 → `0x42` 会话 → `0xD0`/`0xD1` 可靠数据通道
- 应用命令帧头 `0x76768888`：登录 `0x0010`、直播 `0x0001`、云台 `0x1001`、对讲 `0x0006`
- 直播通道 2：32 字节 `LiveAVFrame` 头 + H.265/H.264 Annex-B 帧
- 回放：月历 `1287`、事件列表 `792`、播放控制 `794`
