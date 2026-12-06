# NRL IC-2730 Simulator

用浏览器仿真 IC-2730，或通过 NRL Link 和 NRL2730 机身盒子操作实机。支持电脑、手机、接收音频、PTT和录音。

作者：**BD1EMJ** · [GitHub](https://github.com/moface)

实机面板、手机版和主控端均可查看三项网络耗时。首次打开时，点击页面启用声音；发射时按住 PTT，松手停止。

## 近期优化

- 状态与控制使用长连接，麦克风直接上传二进制音频，减少请求开销。
- 新增发射监听，与接收监听共用播放音量、静音和电平显示。
- 两路监听默认开启，浏览器限制播放时可点击“启用声音”。
- 录音同时保存接收与实际发射话音，完善 PTT 断线释放保护。

## 安装

### Docker（推荐）

先安装 Git、Docker 和 Docker Compose v2，在 Linux、macOS 或 Windows WSL 终端运行：

```sh
git clone https://github.com/moface/nrl-ic-2730-simulator.git
cd nrl-ic-2730-simulator
./deploy/install.sh
```

### Linux

安装 Git、Python 3.11 或以上，然后运行：

```sh
git clone https://github.com/moface/nrl-ic-2730-simulator.git
cd nrl-ic-2730-simulator
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m softhead.server
```

### macOS

安装 Git 和 [Python 3.11 或以上](https://www.python.org/downloads/macos/)，然后运行：

```sh
git clone https://github.com/moface/nrl-ic-2730-simulator.git
cd nrl-ic-2730-simulator
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m softhead.server
```

### Windows

安装 [Git](https://git-scm.com/download/win) 和 [Python 3.11 或以上](https://www.python.org/downloads/windows/)，在 PowerShell 运行：

```powershell
git clone https://github.com/moface/nrl-ic-2730-simulator.git
cd nrl-ic-2730-simulator
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m softhead.server
```

安装后打开 <http://127.0.0.1:8787/softhead/>，无需连接电台即可体验仿真。

## 连接实机

需要 IC-2730、NRL2730 机身盒子，以及可用的 NRL Link 服务器。

1. 在 NRL 服务器注册软机头，机型选择 **14（NRL-2730）**，与机身加入同一房间，各设备使用不同的 SSID。
2. Docker 编辑 `config/config.toml`；命令行部署先将 `config.example.toml` 复制为 `config.toml`。按实际情况填写：

   ```toml
   [nrl]
   enabled = true
   host = "nrl.example.org"
   port = 60050
   callsign = "N0CALL"
   client_ssid = 3
   host_ssid = 0
   hardware_panel_ssids = [1]
   allow_tx = false
   ```

   `client_ssid` 是软机头，`host_ssid` 是机身，`hardware_panel_ssids` 是原机头。需要发射时将 `allow_tx` 改为 `true`。其他选项见 [配置样例](config.example.toml)。
3. 重启程序。Docker 执行 `docker compose restart softhead`；命令行按 Ctrl+C 后重新启动。
4. 打开实机面板，点击“联网”，长按电源键开机。使用前先让原机头脱网。

## 使用

在浏览器地址后使用以下路径：

| 页面 | 路径 |
| --- | --- |
| 仿真页 | `/softhead/` |
| 电脑实机面板 | `/softhead/?mode=live` |
| 手机实机面板 | `/softhead/mobile.html` |
| 简版主控端 | `/softhead/operator.html` |
| 录音管理 | `/softhead/recordings.html` |

- **电源**：长按开关机，短按静音或恢复当前网页声音。
- **旋钮**：点左半边减一格，右半边加一格；按住可连续调节。
- **PTT**：允许麦克风权限后，按住按钮或空格发射，松开停止。远程使用麦克风需要 HTTPS。
- **脱网**：可选择关机后脱网，或直接脱网；直接脱网不会关闭机身。
- **调谐异常**：按页面提示点击“一键关机再开”。

主控端使用独立密码，只提供主频道显示、监听、音量和 PTT；先在完整版联网、开机。需要设置密码时，在配置中添加 `[operator_auth]`，用 `password_file` 指向密码文件。

两路监听默认开启，首次打开若提示声音未启用，点击“启用声音”即可。两路共用播放音量与静音，可分别关闭。

录音页可开关录音、筛选、播放、删除或分享文件。接收和发射话音按日期、小时和频率保存为 MP3；发射按按下 PTT 时的 MAIN 频点归档，不受网页静音和播放音量影响。开启后需保持软机头联网，关闭网页不影响录音。分享链接需登录后播放。

## 更新与数据

Docker 先脱网，再运行 `./deploy/update.sh`。命令行部署先停止程序，运行 `git pull --ff-only`，再用虚拟环境中的 Python 执行 `-m pip install -r requirements.txt` 后重新启动。

Docker 录音保存在 `recordings` 数据卷，命令行默认保存在 `recordings/`。备份时保留配置和录音，勿执行 `docker compose down -v`。Docker 可在 `.env` 设置 `SOFTHEAD_TZ=Asia/Shanghai`，然后运行 `docker compose up -d`，按北京时间归档。

Docker 已包含录音和降噪依赖。命令行部署若需这两项功能，Linux 安装 `libmp3lame0`、`libspeexdsp1`，macOS 执行 `brew install lame speexdsp`；Windows 建议使用 Docker。

[更新日志](CHANGELOG.md) · MIT 许可证 · 本项目与 Icom、NRL Link 及盒子厂商无隶属关系。
