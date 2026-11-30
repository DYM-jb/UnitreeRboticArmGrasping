import serial      # 用于串口通信，读取UWB数据
import json        # 用于解析UWB的JSON数据和封装发布指令
import time        # 用于时间戳和打印控制
import redis       # 用于连接和发布到Redis服务器
import sys         # 用于退出程序
import threading   # 用于多线程处理Redis订阅
import os          # 用于文件路径操作和程序重启
from collections import deque # 用于高效地存储和管理滑动窗口数据

# --- Redis 配置 ---
# 从配置文件读取Redis配置
def load_redis_config():
    """从配置文件加载Redis设置"""
    config_path = os.path.join(os.path.dirname(__file__), "redis_config.json")
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        return config
    except Exception as e:
        print(f"无法加载Redis配置文件 {config_path}: {e}")
        # 使用默认配置
        return {
            "redis_host": "localhost",
            "redis_port": 6379,
            "redis_db": 0,
            "redis_password": "",
            "machine_id": "1",
            "channels": {
                "follow_channel": "follow_channel",
                "voice_channel": "voice_channel"
            }
        }

def get_channel_name(base_channel, machine_id):
    """根据机器ID生成完整的频道名称"""
    if machine_id and machine_id != "auto":
        return f"{base_channel}_{machine_id}"
    return base_channel

# 加载Redis配置
redis_config = load_redis_config()
REDIS_HOST = redis_config["redis_host"]
REDIS_PORT = redis_config["redis_port"]
REDIS_DB = redis_config["redis_db"]
REDIS_PASSWORD = redis_config.get("redis_password", "")
machine_id = redis_config.get("machine_id", "1")
voice_channel = get_channel_name(redis_config["channels"]["voice_channel"], machine_id)

# 全局变量
device_ip = None  # 存储从voice_channel接收到的设备IP
redis_client = None  # Redis客户端
last_command_time = 0  # 上次发送命令的时间
initial_command_sent = False  # 标记是否已发送初始化命令
last_data_time = 0  # 上次接收到有效数据的时间
DATA_TIMEOUT = 5  # 数据超时时间（秒）

# --- UWB 串口配置 ---
UWB_SERIAL_PORT = '/dev/ttyUSB0'   # UWB模块连接的串口设备名
UWB_BAUD_RATE = 115200             # UWB模块的波特率

# --- 控制参数 ---
# 角度控制参数
STATIC_CENTER_DEGREE = 0           # 目标角度（通常是正前方0度）
STATIC_RANGE = 1                   # 静态死区，在该范围内不进行转向
STEERING_GAIN_QUADRATIC = 0.04     # 转向速度的二次方增益
MAX_WZ = 3.0                       # 最大角速度 (rad/s)
MIN_ANGLE_THRESHOLD = 3            # 最小角度阈值
ANGLE_WINDOW_SIZE = 3              # 角度滤波窗口大小

# 距离控制参数
MIN_DISTANCE = 120                 # 最小目标距离 (cm)
MAX_DISTANCE = 150                 # 最大目标距离 (cm)
SPEED_GAIN_QUADRATIC_FORWARD = 0.0002 # 向前移动速度的二次方增益
SPEED_GAIN_QUADRATIC_BACKWARD = 0.0003 # 向后移动速度的二次方增益
MIN_START_VX_FORWARD = 0.05        # 最小启动前进速度
MAX_VX = 1.2                       # 最大线速度 (m/s)
MIN_VX = -1.2                      # 最小线速度 (m/s)
DISTANCE_WINDOW_SIZE = 8           # 距离滤波窗口大小
DISTANCE_OUTLIER_THRESHOLD = 60    # 距离异常值阈值

# 平滑和常量
VX_SMOOTHING_ALPHA = 0.2           # 线速度平滑系数
WZ_SMOOTHING_ALPHA = 0.2           # 角速度平滑系数
DEG_TO_RAD = 3.1416 / 180          # 角度转弧度常量

def simple_smoothing(current, target, alpha):
    """简单的一阶低通滤波器，用于平滑速度指令"""
    return current * (1 - alpha) + target * alpha

def init_redis():
    """初始化Redis连接"""
    global redis_client
    try:
        redis_client = redis.Redis(
            host=REDIS_HOST,
            port=REDIS_PORT,
            db=REDIS_DB,
            password=REDIS_PASSWORD,
            decode_responses=True
        )
        redis_client.ping()
        print(f"[Redis] 已连接到 {REDIS_HOST}:{REDIS_PORT}")
        return True
    except Exception as e:
        print(f"[Redis错误] 连接失败: {e}")
        return False

def voice_listener():
    """监听voice_channel频道，接收device_ip信息"""
    global device_ip, initial_command_sent
    pubsub = redis_client.pubsub()
    pubsub.subscribe(voice_channel)
    
    print(f"[语音订阅] 正在监听频道 '{voice_channel}'...")
    print(f"[语音订阅] 机器ID: {machine_id}")
    
    for message in pubsub.listen():
        if message['type'] == 'message':
            message_data = message['data'].strip()
            if message_data.startswith('device_ip:'):
                device_ip = message_data.split(':', 1)[1]
                print(f"[语音订阅] 接收到设备IP: {device_ip}")
            else:
                device_ip = message_data
                print(f"[语音订阅] 接收到设备IP: {device_ip}")
            
            if not initial_command_sent and device_ip:
                send_initial_command()
                initial_command_sent = True
                global last_data_time
                last_data_time = time.time()

def send_initial_command():
    """发送初始化命令 1061,0,0,0"""
    global device_ip, redis_client
    
    if device_ip is None:
        print("[警告] 设备IP为空，无法发送初始化命令")
        return False
    
    try:
        command = f"{machine_id}:1061,0,0,0"
        device_channel = f"{device_ip}_channel"
        redis_client.publish(device_channel, command)
        print(f"[初始化命令] 已发送到 {device_channel}: {command}")
        return True
    except Exception as e:
        print(f"[初始化命令错误] {e}")
        return False

def send_control_command(vx, wz):
    """发送控制命令到device_ip_channel频道"""
    global device_ip, redis_client, last_command_time
    
    if device_ip is None:
        return False
    
    current_time = time.time()
    if current_time - last_command_time < 0.2:
        return False
    
    try:
        command = f"{machine_id}:1008,{vx:.2f},0,{-wz:.2f}"
        device_channel = f"{device_ip}_channel"
        redis_client.publish(device_channel, command)
        last_command_time = current_time
        return True
    except Exception as e:
        print(f"[发送命令错误] {e}")
        return False

def extract_json_objects(raw_text):
    """从持续的串口数据流中提取完整的JSON对象"""
    brace_count = 0
    start_idx = None
    json_list = []
    for idx, char in enumerate(raw_text):
        if char == '{':
            if brace_count == 0:
                start_idx = idx
            brace_count += 1
        elif char == '}':
            brace_count -= 1
            if brace_count == 0 and start_idx is not None:
                json_str = raw_text[start_idx:idx+1]
                json_list.append(json_str)
                start_idx = None
    return json_list

def restart_program():
    """重启程序并打印一行重启日志"""
    # 只打印一行包含时间的重启日志
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 程序因{DATA_TIMEOUT}秒未接收数据重启")
    python = sys.executable
    os.execv(python, [python] + sys.argv)

def main():
    global last_data_time
    angle_window = deque(maxlen=ANGLE_WINDOW_SIZE)
    distance_window = deque(maxlen=DISTANCE_WINDOW_SIZE)
    current_vx = 0.0
    current_wz = 0.0
    last_print_time = time.time()
    last_data_time = time.time()  # 初始化数据时间
    
    try:
        # 1. Redis 连接
        if not init_redis():
            print("[错误] Redis 连接失败")
            sys.exit(-1)
        
        # 2. 启动语音订阅线程
        voice_thread = threading.Thread(target=voice_listener, daemon=True)
        voice_thread.start()
        
        # 3. UWB 串口连接
        with serial.Serial(UWB_SERIAL_PORT, UWB_BAUD_RATE, timeout=0.1) as uwb_ser:
            print(f"[UWB 串口] 已打开：{UWB_SERIAL_PORT}。正在等待设备IP...")
            data_buffer = ""
            time.sleep(0.5)
            
            while True:
                # 检查数据超时
                if time.time() - last_data_time > DATA_TIMEOUT:
                    restart_program()
                
                # 4. 读取和解析 UWB 数据
                raw_data = uwb_ser.read(uwb_ser.in_waiting or 1).decode('utf-8', errors='ignore')
                data_buffer += raw_data
                json_strings = extract_json_objects(data_buffer)
                
                for json_str in json_strings:
                    try:
                        uwb_data = json.loads(json_str)
                        raw_angle = uwb_data.get("a")
                        raw_distance = uwb_data.get("d")

                        if raw_angle is not None and raw_distance is not None:
                            # 更新最后接收数据时间
                            last_data_time = time.time()
                            
                            # 5. 执行滤波和控制计算
                            angle_window.append(raw_angle)
                            filtered_angle = sum(angle_window) / len(angle_window) if angle_window else 0.0
                            distance_window.append(raw_distance)
                            filtered_distance = sum(distance_window) / len(distance_window) if distance_window else 0.0
                            
                            # 计算目标线速度 (vx)
                            if MIN_DISTANCE <= filtered_distance <= MAX_DISTANCE:
                                target_vx = 0.0
                            elif filtered_distance > MAX_DISTANCE:
                                distance_error = filtered_distance - MAX_DISTANCE
                                target_vx = min(SPEED_GAIN_QUADRATIC_FORWARD * (distance_error ** 2), MAX_VX)
                                target_vx = max(target_vx, MIN_START_VX_FORWARD)
                            else:
                                distance_error = MIN_DISTANCE - filtered_distance
                                target_vx = max(-SPEED_GAIN_QUADRATIC_BACKWARD * (distance_error ** 2), MIN_VX)

                            # 计算目标角速度 (wz)
                            angle_error = filtered_angle - STATIC_CENTER_DEGREE
                            if abs(angle_error) <= STATIC_RANGE or abs(filtered_angle) < MIN_ANGLE_THRESHOLD:
                                target_wz = 0.0
                            else:
                                target_wz = -STEERING_GAIN_QUADRATIC * (angle_error ** 2) * (1 if angle_error > 0 else -1)
                                target_wz *= DEG_TO_RAD
                                target_wz = max(-MAX_WZ, min(target_wz, MAX_WZ))

                            # 6. 应用速度平滑
                            current_vx = simple_smoothing(current_vx, target_vx, VX_SMOOTHING_ALPHA)
                            current_wz = simple_smoothing(current_wz, target_wz, WZ_SMOOTHING_ALPHA)
                            
                            # 7. 发送控制命令
                            if send_control_command(current_vx, current_wz) and time.time() - last_print_time >= 0.5:
                                print(f"[已发送命令] 线速度 (vx): {current_vx:.2f} | 角速度 (wz): {current_wz:.2f} | 设备IP: {device_ip}")
                                last_print_time = time.time()

                    except json.JSONDecodeError:
                        pass
                
                # 清理数据缓冲区
                if json_strings:
                    last_json_end = data_buffer.rfind(json_strings[-1]) + len(json_strings[-1])
                    data_buffer = data_buffer[last_json_end:]
                
                time.sleep(0.01)

    except serial.SerialException as e:
        print(f"[错误] UWB 串口故障: {str(e)}")
        sys.exit(-1)
    except redis.exceptions.ConnectionError as e:
        print(f"[错误] Redis 连接失败: {str(e)}")
        sys.exit(-1)
    except KeyboardInterrupt:
        print("\n[用户终止] UWB 发布端已停止")

if __name__ == "__main__":
    main()
    