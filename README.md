# 千鸟物联摄像头 · Home Assistant 本地直连集成

通过 PPCS 局域网直连协议接入使用「千鸟物联 / V360 Pro / CloudBirds」App 的双镜头云台摄像头。

**完全自包含**：不依赖外部守护进程、Docker 容器、ffmpeg、Android 桥接 App 或云端上传；仅使用 Python 标准库与 Home Assistant 内置的 PyAV、Pillow。

## 功能

- 双镜头合成实时画面（原生 HEVC 1920×2160，集成内用 PyAV 解码并输出 JPEG）
- 云台 8 方向 + 停止，按钮实体 + `qianniao_cam.ptz` 服务
- 会话保活与断线自动重连
- 设备状态属性（在线、解码帧数、帧率、最近云台指令等）

## 前置条件

1. Home Assistant 2025.x 及以上（需内置 `av` 与 `PIL`）。
2. 摄像头与 HA 主机处于**同一局域网**，且可收到 UDP 广播 `192.168.x.255:32108`。
3. 摄像头已通过官方 App 完成配网绑定，并已获取该设备的 **设备密码**（App 的「分享」或设备列表接口中的加密 `pwd` 字段）。
4. 新会话建立时摄像头仍需要访问一次其 P2P  rendezvous 服务器；建立后视频与云台均走局域网。

## 安装

将 `custom_components/qianniao_cam` 目录复制到 HA 配置目录：

```
<HA_CONFIG>/custom_components/qianniao_cam/
├── __init__.py
├── camera.py
├── button.py
├── manifest.json
├── config_flow.py
├── strings.json
├── translations/en.json
└── services.yaml
```

重启 Home Assistant，然后在「设置 → 设备与服务 → 添加集成」中搜索「千鸟物联摄像头」，按**设置引导程序**填写：

- 摄像头 IP 地址
- 设备 DID（可选，仅用于识别）
- 设备密码（官方 App 绑定时使用的设备密码）

所有凭据只保存在本地 HA 配置中。安装后在「设备」页面会出现**一个名为「千鸟物联摄像头」的设备**，其下整合了全部实体，可在集成卡片点「配置」随时修改参数：

- 实时画面（摄像头）
- 云台上 / 下 / 左 / 右 / 停止（按钮）
- 服务 `qianniao_cam.ptz`，参数 `direction`（`up`/`down`/`left`/`right`/`up-left`/`up-right`/`down-left`/`down-right`/`stop`）与 `duration`（秒，默认 0.6）

若希望免手填，也可以在 `configuration.yaml` 中添加一次导入配置（导入后会自动生成配置条目，可从 YAML 删除）：

```yaml
qianniao_cam:
  host: 192.168.x.x
  did: XXXX-XXXXXX-XXXXX
  password: <设备密码>
```

服务调用示例：

```yaml
service: qianniao_cam.ptz
data:
  direction: left
  duration: 1.0
```

## 隐私说明

本仓库不包含任何真实设备 IP、DID、设备密码、账号 ID、令牌或抓包数据；所有敏感凭据均由用户在本地 `configuration.yaml` 中自行填写。

## 协议参考

- PPCS LAN 直连：UDP `32108` 广播发现 → `0x41` 响应 → `0x42` 会话 → `0xD0`/`0xD1` 可靠数据通道
- 应用命令帧头 `0x76768888`：登录 `0x0010`、直播 `0x0001`/`0x0003`、云台 `0x1001`
- 直播通道 2：32 字节 `LiveAVFrame` 头 + H.265/H.264 Annex-B 帧
- 参考项目：[juaanhb/camviewer](https://github.com/juaanhb/camviewer)、[GainSec/Super-Awesome-AI-Driver](https://github.com/GainSec/Super-Awesome-AI-Driver)
