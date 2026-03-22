# 混凝土试块养护箱控制系统

本仓库包含两个可直接使用的部分：

1. **Arduino Mega 2560 固件**：读取 SHT41 温湿度，控制 TEC、加热片、循环风扇和外置加湿器。
2. **电脑端监控程序**：通过 USB 串口查看实时状态、切换自动/手动模式，并设置目标参数。

## 1. 系统架构说明与假设

### 1.1 硬件组成
- 主控：Arduino Mega 2560
- 传感器：SHT41（I2C）
- 执行器：
  - TEC1-12706 半导体制冷套件（MOSFET 驱动）
  - 12V 硅胶加热片（MOSFET 驱动）
  - 箱内循环风扇（MOSFET 驱动，可软件开关）
  - 220V 外置加湿器（5V 继电器模块驱动，220V 仅在继电器负载侧） 
- 上位机：电脑通过 USB 与 Arduino Mega 通信

### 1.2 软件分层
- **传感器层**：基于 `Wire` 直接访问 SHT41，不依赖第三方 Arduino 库。
- **控制层**：使用带回差的开关控制，不使用 PID。
- **安全层**：传感器读数失败时，所有执行器关闭；制冷和加热在软件中互锁。
- **通信层**：使用固定格式的串口文本协议，便于长期运行和调试。
- **上位机层**：Python + Tkinter 图形界面，使用 `pyserial` 实现串口通信。

### 1.3 控制策略假设
- 默认目标值：20.0°C、95.0%RH。
- 温度控制采用围绕目标温度的双向回差：
  - 低于目标温度一定范围后启动加热；回到目标上方后停止加热。
  - 高于目标温度一定范围后启动 TEC；回到目标下方后停止 TEC。
- 湿度控制采用回差：
  - 低于目标湿度一定范围后启动加湿器。
  - 高于目标湿度一定范围后停止加湿器。
- 风扇在自动模式下默认常开，用于均匀箱内空气；手动模式下可单独开关。
- 手动模式设置 30 秒命令超时；若电脑端掉线且长期不发命令，控制器会自动回到自动模式，避免设备长时间滞留在人工控制状态。

### 1.4 引脚分配
以下引脚均可根据布线再调整，且不会与 I2C 冲突：

| 功能 | 引脚 | 说明 |
| --- | --- | --- |
| SHT41 SDA | 20 | Arduino Mega 硬件 I2C |
| SHT41 SCL | 21 | Arduino Mega 硬件 I2C |
| TEC MOSFET | 6 | 数字输出 |
| 加热片 MOSFET | 7 | 数字输出 |
| 风扇 MOSFET | 8 | 数字输出 |
| 加湿器继电器 | 9 | 数字输出 |

> 默认假设 MOSFET/继电器模块为 **高电平导通**。如果你的模块是低电平触发，请把 `digitalWrite(... HIGH/LOW)` 的逻辑整体反相。

## 2. Arduino 固件

固件路径：`firmware/concrete_curing_box/concrete_curing_box.ino`

### 2.1 固件能力
- 周期性读取 SHT41 温湿度。
- 自动模式下按回差策略控制温湿度。
- 手动模式下允许上位机单独控制 TEC / 加热 / 风扇 / 加湿器。
- 加热与制冷严格互锁，永不同时开启。
- 传感器异常时进入安全状态。
- 周期性上报 `STATUS` 遥测行。

### 2.2 关键参数集中位置
所有关键参数都在固件顶部 `namespace Config` 中集中定义，便于后续调试：
- 执行器引脚
- 默认目标温湿度
- 温度/湿度回差
- 采样周期
- 遥测周期
- 手动模式超时
- 安全模式风扇状态

## 3. 电脑端监控程序

程序路径：`monitor/curing_box_monitor.py`

### 3.1 功能说明
- 自动扫描并选择串口。
- 连接 Arduino 后自动发送 `PING` 和 `GET`。
- 实时显示：
  - 温度
  - 湿度
  - 模式
  - 传感器状态
  - 故障字
  - TEC / 加热 / 风扇 / 加湿器状态
- 支持：
  - 切换 AUTO / MANUAL 模式
  - 设置目标温度
  - 设置目标湿度
  - 手动控制 4 路输出
  - 一键发送安全停机命令
- 带事件日志，便于长期值守和排查串口问题。

### 3.2 运行环境
- Python 3.10+
- `pyserial`
- `tkinter`（多数桌面 Python 自带）

安装依赖：

```bash
pip install pyserial
```

运行程序：

```bash
python3 monitor/curing_box_monitor.py
```

## 4. 串口协议说明

### 4.1 基本规则
- 波特率：`115200`
- 行结束：`\n`
- 编码：UTF-8 文本
- 一条命令一行
- 设备应答分为三类：
  - `ACK;...`：命令成功
  - `ERR;...`：命令失败
  - `STATUS;...`：状态上报

### 4.2 Arduino 主动上报
Arduino 每 2 秒主动发送一次：

```text
STATUS;mode=AUTO;temp=20.12;rh=95.63;targetTemp=20.00;targetRh=95.00;tec=0;heater=0;fan=1;humidifier=0;sensorOk=1;fault=OK
```

### 4.3 上位机可发送命令

#### 心跳/查询
```text
PING
GET
SAFE
```

#### 设置控制器参数
```text
SET;MODE=AUTO
SET;MODE=MANUAL
SET;TARGET_TEMP=20.0
SET;TARGET_RH=95.0
```

#### 手动控制输出（仅 MANUAL 模式有效）
```text
OUTPUT;TEC=ON
OUTPUT;TEC=OFF
OUTPUT;HEATER=ON
OUTPUT;HEATER=OFF
OUTPUT;FAN=ON
OUTPUT;FAN=OFF
OUTPUT;HUMIDIFIER=ON
OUTPUT;HUMIDIFIER=OFF
```

### 4.4 设计原则
- 用 `key=value` 文本字段，便于串口调试助手直接观察。
- 不依赖 JSON，减少 Arduino 端 RAM 压力。
- 字段名固定，适合电脑端长期解析。
- 即使出现错误，也通过 `ERR;...` 明确反馈。

## 5. README 风格的运行说明

### 5.1 接线前注意事项
1. Arduino Mega 只负责逻辑控制，不直接承载 12V/220V 大功率负载。
2. 所有 12V 设备共地，Arduino GND 与 MOSFET 模块控制地必须共地。
3. 外置 220V 加湿器只走继电器触点，不要把 220V 引入 Arduino 板。
4. TEC 和加热片电流较大，请按实际功率选择足够余量的 12V 电源、线径与散热。
5. SHT41 建议安装在不被加湿器出雾口直接冲刷的位置，避免冷凝水直接打湿传感器。

### 5.2 烧录 Arduino 固件
1. 打开 Arduino IDE。
2. 载入 `firmware/concrete_curing_box/concrete_curing_box.ino`。
3. 开发板选择 **Arduino Mega or Mega 2560**。
4. 处理器选择 **ATmega2560**。
5. 连接 USB 后点击上传。

### 5.3 启动电脑端程序
1. 安装 Python 依赖：
   ```bash
   pip install pyserial
   ```
2. 启动监控程序：
   ```bash
   python3 monitor/curing_box_monitor.py
   ```
3. 点击 **Refresh Ports**。
4. 选择 Arduino 对应串口后点击 **Connect**。
5. 默认推荐保持 **AUTO** 模式运行。

### 5.4 自动模式行为
- 温度低于目标温度回差下限时，开启加热。
- 温度高于目标温度回差上限时，开启 TEC。
- 湿度低于目标湿度回差下限时，开启加湿器。
- 风扇默认常开。
- 加热与制冷互锁。

### 5.5 手动模式行为
- 只能在电脑端切换到 `MANUAL` 后手动控制输出。
- 若 30 秒未收到新的串口命令，控制器自动退回 `AUTO` 模式。
- 手动下若同时请求 TEC 与加热，固件会自动关掉加热，保持互锁安全。

### 5.6 故障与安全状态
- SHT41 读数失败：
  - `sensorOk=0`
  - `fault=SHT41_COMM` 或 `SENSOR_INVALID`
  - 所有执行器关闭
- 通讯异常或上位机关闭：
  - 手动模式超时后回到自动模式
- 若需要人为紧急停机：
  - 上位机点击 **Safe Stop**
  - 或直接断开 12V 负载电源

## 6. 文件清单

```text
firmware/concrete_curing_box/concrete_curing_box.ino   Arduino 固件
monitor/curing_box_monitor.py                           上位机程序
README.md                                               方案说明与使用文档
```
