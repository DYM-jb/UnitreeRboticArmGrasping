# GO2 机器狗 + 机械臂联合控制台

一个网页控制台，**同一页面同时控制 Unitree GO2 机器狗和加装机械臂**。连上狗热点后打开网页即可操作，无需命令行。

## 功能

- **机器狗**：WASD/QE 移动、方向键、空格急停，实时视频回传；断线后台自动重连
- **机械臂**：末端坐标控制、底座旋转、夹爪开合（0 键一键开/关、运动中可打断反向）
- **形态动作序列**：记录多个形态位姿，勾选后按顺序走真实轨迹；支持到位检测、循环往复、夹爪角度复原
- **持久化**：形态与动作序列存本地，重启不丢，只能手动删除
- **安全机制**：默认使能锁、急停、看门狗、软限位
- **免手动启动**：Windows 开机后台自启服务，桌面图标一键打开 Edge 应用窗口

## 系统架构

```
网页(127.0.0.1:8080)
   │  go2_console.py (Flask, 本机)
   ├── GO2 WebRTC ──→ 狗 192.168.12.1        (视频/移动)
   └── HTTP 代理 ──→ 树莓派 192.168.12.101:8090 (arm_bridge.py)
                          │ USB 串口
                          └──→ 机械臂下位机 (T:101/104/105/106 协议)
```

## 快速开始

### 场景 A：连接狗热点（单 WiFi，同时控制狗和机械臂）

1. 电脑和树莓派都连接狗热点 `15729`（密码见下方「安全提示」）
2. 狗 IP `192.168.12.1`，树莓派 WiFi IP `192.168.12.101`
3. 双击桌面图标「GO2控制台_双击启动.vbs」，或在浏览器打开 `http://127.0.0.1:8080/`
4. 点「使能控制」后即可操作

### 场景 B：网线直连树莓派（调试机械臂）

1. 电脑以太网设 `192.168.168.100/24`，树莓派 eth0 `192.168.168.101/24`
2. 用 `sync_arm_*_wired.py` 系列脚本同步程序到树莓派

### 启动控制台服务

```bash
# Windows 后台静默启动（无黑窗口）
.venv\Scripts\pythonw.exe go2_console.py --no-browser --ip 192.168.12.1 --arm-host 192.168.12.101

# 前台调试（有日志输出）
.venv\Scripts\python.exe go2_console.py --no-browser --ip 192.168.12.1
```

开机自启：把 `GO2控制台_开机自启.vbs` 放入 Windows 启动文件夹。

## 主要文件

| 文件 | 作用 |
|------|------|
| `go2_console.py` | 核心后端 + 内嵌网页前端（控制台主体） |
| `go2_link.py` | GO2 WebRTC 连接封装 |
| `arm_bridge.py` | 树莓派端机械臂 HTTP↔串口桥接程序 |
| `arm_bridge.service` | 树莓派 systemd 用户服务配置 |
| `arm_config.json` | 机械臂关节 ID/限位配置 |
| `sync_arm_*.py` | 同步程序到树莓派的脚本（WiFi / 网线两种） |
| `GO2控制台_*.vbs` | Windows 开机自启 / 桌面启动器 |
| `unitree_sdk2_python/` | 宇树官方 Python SDK（WebRTC/DDS） |
| `vendor_src/` | 机械臂厂商参考源码 |
| `*.html` | 方案评估、实施说明文档 |

其余 `arm_*.py`、`dds_*.py`、`probe_*.py`、`verify_*.py` 为开发过程中的诊断、测试、部署脚本，保留供排查使用。

## 依赖

Python 3.10+，主要包：`flask`、`aiortc`、`pycryptodome`、`requests`、`wasmtime`、`numpy`、`opencv-python-headless`、`paramiko`（同步脚本用）。详见 `g2meta.json` 中的 `requires_dist`。

```bash
pip install flask aiortc pycryptodome requests wasmtime numpy opencv-python-headless paramiko
```

## 安全提示

本仓库为**私有仓库**，但代码中保留了设备接入凭证的历史写法（如狗热点密码、树莓派 SSH 密码 `12345678`、内网 IP）。这些是**设备本地密码**，不是 GitHub 账号密码，但：

- 若将来改为公开仓库，请先把所有明文密码替换为占位符并从环境变量读取
- 建议部署到新环境时修改狗热点和树莓派的默认密码
- `sync_arm_*.py` 中部分脚本已支持 `RPI_PASS` 环境变量覆盖

## 免责声明

本项目为个人学习和实验用途，非 Unitree 官方产品。机械臂运动有物理风险，使用时确保场地安全、随时可用急停。
