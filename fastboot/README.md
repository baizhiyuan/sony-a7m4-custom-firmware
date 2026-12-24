# Fastboot 维护脚本与启动文件

**刷写可能损坏相机或丢失数据。仅适用于 Sony ILCE-7M4（A7 IV / A7M4），以官方 V6.02 为修改基线。先备份本机，使用原厂电池，写入期间保持供电。**

便携版支持 Windows 10/11 x64，自带 Python 及依赖。仍需 Multi 接口刷机线和 RP2040-Zero。[接线说明](../docs/wiring.md)。源码运行需要 Python 3.11+。

## 文件与操作

| 文件或入口 | 用途 |
|---|---|
| [fastboot.bin](assets/fastboot.bin) | 加载到相机 RAM 的 Fastboot 服务程序 |
| [uart_boot.ino.uf2](assets/uart_boot.ino.uf2) | RP2040-Zero 串行启动桥，首次按住 BOOTSEL 接入后写入 |
| [进入fastboot.bat](../advanced/进入fastboot.bat) | 启动相机 Fastboot 服务，不读取或刷写分区 |
| [退出fastboot开机.bat](../advanced/退出fastboot开机.bat) | 发送 reboot，让相机退出 Fastboot |
| [备份全部数据.bat](../advanced/备份全部数据.bat) | 保存 payload 提供的全部 eMMC 分区，包括 boot0/boot1、分区表和校验值 |
| [查看或设置固件版本.bat](../advanced/查看或设置固件版本.bat) | 查看版本，或修改相机报告的版本号 |
| [刷入验签跳过版更新器.bat](../advanced/刷入验签跳过版更新器.bat) | 从本机备份生成自有公钥及 verifyKey 补丁，确认后刷写并读回 |
| [恢复官方验签公钥.bat](../advanced/恢复官方验签公钥.bat) | 从同机官方原始备份恢复更新器公钥及验签代码 |
| [恢复已备份的分区.bat](../advanced/恢复已备份的分区.bat) | 从同机完整备份恢复指定的一个分区，确认后刷写并读回 |
| [一键救砖_从SD卡恢复.bat](../advanced/一键救砖_从SD卡恢复.bat) | 相机已进入 Fastboot 时，准备恢复标志并重启，由机内更新器读取卡槽1的 BODYDATA.DAT |
| [只检查fastboot连接.bat](../advanced/只检查fastboot连接.bat) | 只枚举设备和查询型号，不读写分区或重启 |
| [安装Fastboot驱动.bat](../advanced/安装Fastboot驱动.bat) | 打开随包 WinUSB 安装器，新电脑首次安装需管理员确认 |

“全部数据”指此 payload 能读取的 eMMC 分区；独立 CP NOR、其他 MCU 和全部硬件状态不在该备份范围内。版本修改只改变报告版本，不安装其他固件功能。自有公钥用于更新包 RSA 验签，verifyKey 补丁不会取消该 RSA 验签。

## 准备环境

### 便携版

完整解压便携版 ZIP，直接双击对应 BAT；无需安装系统 Python、下载库或配置 PATH。包内已有电脑端 Fastboot、配套 DLL、SquashFS 工具、Python 及依赖库，并登记好资源清单。`setup.bat` 在便携包中仅作资源检查。

已有正确驱动可直接运行。新电脑在相机进入 Fastboot 后，运行“安装Fastboot驱动”；在 Zadig 中选择 **Device → Load Preset Device**，载入包内 `vendor/local/driver/A7M4-Fastboot.cfg`，确认 **VID 18D1 / PID 4EE0** 和 **WinUSB** 后安装。安装需要管理员授权；完成后运行只读连接检查。预设包含 Fastboot 所需的设备接口 GUID，无需关闭驱动签名检查。

便携包携带组件许可和 GPL/LGPL 工具的对应源码。源码包仍按下方步骤自行准备资源。

### 源码包

1. 完整解压 Release 压缩包，双击根目录 `setup.bat` 安装 Python 依赖。
2. 自行准备 [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools)、[Google USB Driver](https://developer.android.com/studio/run/win-usb) 和 [squashfs-tools-ng 1.3.2](https://github.com/AgentD/squashfs-tools-ng/tree/v1.3.2) 的 Windows 工具及许可文件。这些外部发行包未重新打包。
3. 登记资源（路径替换为本机实际目录）：

```powershell
.\.venv\Scripts\python.exe tools/prepare_fastboot_resources.py --platform-tools C:/tools/platform-tools --usb-driver C:/tools/usb_driver --squashfs C:/tools/squashfs-tools-ng
.\.venv\Scripts\python.exe -m a7m4 doctor
```

SquashFS 目录可直接包含 EXE/DLL，或使用其原发行包的 `bin/` 结构。完整资源要求见[环境说明](../docs/setup.md)。UF2 内的 UART_TX 是历史构建选项；这些维护入口只使用启动桥命令 1–5，不提供交互 UART 发射。

## 使用顺序

进入 Fastboot → 备份全部数据 → 按需查看/设置版本或修改更新器 → 退出 Fastboot。

涉及修改的入口会在本次连接中先完成全部 eMMC 分区备份，再显示待写内容并要求输入确认文字。没有随包分发预制机身分区镜像。恢复官方验签时，应选择修改前、具有官方公钥和原始验签代码的同机完整备份；修改后的备份不能充当官方原件。

源码分别位于 [a7m4](../a7m4/) 和 [source](source/)。启动文件的来源、构建资料及许可范围见 [SOURCES.md](SOURCES.md)，文件身份见 [assets/manifest.json](assets/manifest.json)。

### 写入失败时

如果提示 `READBACK_MISMATCH`，或写入中途报错：

1. 不要退出 Fastboot、不要重启，保持相机供电和连接。
2. 运行“恢复已备份的分区”。它先问备份保存位置，直接回车，等待重新完整备份。
3. 工具会列出写入失败的分区，以及失败之前的那份完整备份。接下来的两个问题都直接回车，就会使用它们。
4. 按提示输入确认文字。看到 `"status": "verified"`，或提示“不需要恢复”，才可以退出 Fastboot。恢复时又失败，就从第 2 步重来，工具仍会给出同一份备份。

工具没有列出备份时（例如换了电脑），需要自己填写：

- 备份目录填写入失败**之前**的那份。默认位置是 `%LOCALAPPDATA%\A7M4Toolkit\backups`，文件夹名以日期和时间开头。失败之后做的备份里，这个分区可能已经损坏。
- 分区名填出错的那一个：修改版本对应 `nflasha2`，刷入更新器、恢复官方验签公钥对应 `nflasha1`。

相机已经退出 Fastboot、重启过或者不能开机时，不要反复开机。接好 RP2040 和 USB 线，运行同一个入口，它会先重新进入 Fastboot。

工具只接受同一台相机、内容核对一致的完整备份；“一键救砖”自己的备份只有六个分区，不能用在这里。核对相机要读取 `nflasha2` 里的资料，所以它损坏时，备份结束时可能提示 `FAT`、`FAT_FILE` 或 `IDENTITY`，选完分区后可能提示 `CAMERA_BINDING`；备份之后相机又正常使用过，也可能提示 `CAMERA_BINDING`。出现这些提示时，这次恢复没有写入任何内容：请停在 Fastboot、保持供电，保留全部备份和 `plans` 记录，带上完整提示求助。不要改用其他机身的镜像。

## 从 SD 卡恢复

先确认相机已进入 Fastboot，并将适用的 `BODYDATA.DAT` 放在卡槽1根目录。运行“只检查fastboot连接”确认连接，再运行“一键救砖_从SD卡恢复”。脚本备份恢复所需的六个分区，核对更新环境，准备并写入恢复标志，完整读回后发出重启；该恢复备份不等于全部 eMMC 备份。

此入口没有第二次交互确认。只接受内置配置列明的精确更新环境，不能覆盖所有变砖原因；包内不包含固件 DAT。适用条件及状态说明见[一键救砖指南](../methods/00-sd-recovery/README.md)。

## 命令行

```powershell
python -m a7m4 install-driver
python -m a7m4 enter
python -m a7m4 maintain --action backup --already-fastboot
python -m a7m4 maintain --action set_version --already-fastboot
python -m a7m4 maintain --action unlock --already-fastboot
python -m a7m4 maintain --action restore_official --already-fastboot
python -m a7m4 maintain --action restore --already-fastboot
python -m a7m4 exit
```

便携包使用 `runtime/python/python.exe` 代替上面的 `python`。
