#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import serial
import time
import sys
import tty
import termios
import json
import redis
import threading
import os

# ==================== Global Configuration Parameters ====================
SERIAL_PORT = '/dev/ttyUSB1'
BAUDRATE = 115200

# 从配置文件读取Redis配置
def load_redis_config():
    """从配置文件加载Redis设置"""
    config_path = "/home/unitree/zulin/redis_config.json"
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        return config
    except Exception as e:
        print(f"无法加载Redis配置文件 {config_path}: {e}")
        # 使用默认配置
        return {
            "redis_host": "g1-redis.local",
            "redis_port": 6379,
            "redis_db": 0,
            "redis_password": "",
            "machine_id": "1",
            "channels": {
                "arm_channel": "arm_channel"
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
machine_id = redis_config.get("machine_id", "1")
REDIS_CHANNEL = get_channel_name(redis_config["channels"]["arm_channel"], machine_id)
# Global variables
current_x = 94.9    # Current X coordinate (mm)
current_y = -8.3    # Current Y coordinate (mm)
current_z = 1.6     # Current Z coordinate (mm)
current_rotation = 4.07    # �����ؽ���ת�Ƕ� (rad)
current_gripper_angle = 3.48     # ��צ��ʼ�Ƕ� (rad) - �պ�״̬

move_step = 50.0    # Movement step (mm)
rot_step = 0.5      # Rotation step (rad)

# ��צ�������ؼ��޸ģ��ֲ��������ã�
gripper_open_angle = 1.28   # ����ſ��Ƕ� (rad)
gripper_close_angle = 3.48   # ���պϽǶ� (rad)
gripper_step_angle = 0.2   # ÿ�ηֲ��ƶ��Ƕ� (rad) - �ɸ�����Ҫ����
gripper_speed = 200         # ��צ�ƶ��ٶȣ����ٰ�ȫ��
gripper_acc = 5             # ��צ���ٶ�

# Redis client
redis_client = None

def print_controls():
    """Display control interface"""
    print("\n" + "="*60 + " Robotic Arm Control (Step Mode) " + "="*60)
    print(f"Current Position: X={current_x:.1f}mm | Y={current_y:.1f}mm | Z={current_z:.1f}mm | Rotation={current_rotation:.2f}rad")
    print(f"Current Gripper Angle: {current_gripper_angle:.2f}rad (Step: {gripper_step_angle}rad)")
    print(f"Gripper Range: {gripper_open_angle:.2f} (open) ~ {gripper_close_angle:.2f} (close) rad")
    print("\nRedis Commands:")
    print("  J001 : X+ (right)     J002 : X- (left)")
    print("  J003 : Y+ (forward)   J004 : Y- (backward)")
    print("  J005 : Z+ (up)        J006 : Z- (down)")
    print("  J007 : Open gripper (step)   J008 : Close gripper (step)")  # ��ע�ֲ�����
    print("  J009 : Custom home position (X=50.0, Y=0.0, Z=50.0)")
    print("\nPress CTRL+C to safely exit and release all resources")
    print("="*133 + "\n")

def init_serial():
    """Initialize serial connection"""
    print(f"[Serial Init]: Connecting to port {SERIAL_PORT}...")
    
    try:
        ser = serial.Serial(
            port=SERIAL_PORT,
            baudrate=BAUDRATE,
            timeout=1,
            dsrdtr=None
        )
        ser.setRTS(False)
        ser.setDTR(False)
        time.sleep(2)
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        print(f"[Serial Init]: Port {ser.name} ready")
        return ser
    except serial.SerialException:
        print(f"[Serial Init]: Port {SERIAL_PORT} not available")
        return None

def init_redis():
    global redis_client
    try:
        redis_client = redis.Redis(
            host=REDIS_HOST,
            port=REDIS_PORT,
            db=REDIS_DB,
            password=redis_config.get("redis_password", ""),
            decode_responses=False
        )
        redis_client.ping()
        print(f"Redis YES: Connection successful to {REDIS_HOST}:{REDIS_PORT}")
        print(f"Redis Channel: {REDIS_CHANNEL}")
        return True
    except Exception as e:
        print(f"Redis NO: {e}")
        return False

def send_command(ser, command, wait_for_completion=False):
    """Send command to robotic arm"""
    try:
        # ��ջ�����
        time.sleep(0.1)
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        time.sleep(0.1)
        
        # ��������
        cmd_str = json.dumps(command) + '\n'
        print(f"[Send]: {cmd_str.strip()}")
        
        ser.write(cmd_str.encode('utf-8'))
        ser.flush()
        
        # �ȴ���Ӧ
        wait_time = 1.0 if wait_for_completion else 0.3
        time.sleep(wait_time)
        
        # ��ȡ��Ӧ
        response = ""
        if ser.in_waiting > 0:
            response = ser.read(ser.in_waiting).decode('utf-8')
            print(f"[Receive]: {response.strip()}")
        
        return True
        
    except Exception as e:
        print(f"[Command Error]: {e}")
        return False

def move_arm(ser, axis, direction):
    global current_x, current_y, current_z, current_rotation
    
    # ����Ŀ������/�Ƕȣ������µ�ǰ�������ᣩ
    if axis == 'x':
        current_x += move_step * direction
    elif axis == 'y':
        current_y += move_step * direction
    elif axis == 'z':
        current_z += move_step * direction
    elif axis == 'rotation':
        current_rotation += rot_step * direction
    
    print(f"[Motion] Moving {axis} axis, direction: {direction}")
    print(f"[Motion] New position: X={current_x:.1f}, Y={current_y:.1f}, Z={current_z:.1f}, Rotation={current_rotation:.2f}, Gripper={current_gripper_angle:.2f}rad")
    
    # ���ģ������ƶ�ָ���Я����ǰ��צ�Ƕȣ�ȷ����צ��������ı�
    if axis == 'rotation':
        success = send_command(ser, {
            "T": 101,  # CMD_SINGLE_JOINT_CTRL
            "joint": 1,  # 1 = BASE_JOINT
            "rad": current_rotation,
            "spd": 0,
            "acc": 10
        }, wait_for_completion=False)
    else:
        success = send_command(ser, {
            "T": 1041,  # CMD_XYZT_DIRECT_CTRL
            "x": current_x,
            "y": current_y,
            "z": current_z,
            "t": current_gripper_angle  # �ؼ���ʼ��ʹ�õ�ǰ��צ�Ƕ�
        }, wait_for_completion=False)
    
    return success

def control_gripper_step(ser, action):
    global current_gripper_angle
    
    # ������һ���Ƕȣ����ݶ������ͣ�
    if action == 'open':
        # �ſ����Ƕȼ�С��ÿ�μ���gripper_step_angle
        next_angle = current_gripper_angle - gripper_step_angle
        # ������С�Ƕȣ���С������ſ��Ƕȣ�
        next_angle = max(next_angle, gripper_open_angle)
    else:  # close
        # �պϣ��Ƕ�����ÿ������gripper_step_angle
        next_angle = current_gripper_angle + gripper_step_angle
        # �������Ƕȣ����������պϽǶȣ�
        next_angle = min(next_angle, gripper_close_angle)
    
    # ����Ƿ��Ѵﵽ����λ��
    if next_angle == current_gripper_angle:
        limit_type = "maximum open" if action == 'open' else "maximum close"
        print(f"\n[Gripper]: Already at {limit_type} angle ({current_gripper_angle:.2f}rad)")
        return False
    
    # ִ�зֲ��ƶ�
    print(f"\n[Gripper]: {'Opening' if action == 'open' else 'Closing'} step (from {current_gripper_angle:.2f} to {next_angle:.2f}rad)")
    
    success = send_command(ser, {
        "T": 106,  # CMD_EOAT_HAND_CTRL
        "cmd": next_angle,
        "spd": gripper_speed,
        "acc": gripper_acc
    }, wait_for_completion=True)
    
    if success:
        current_gripper_angle = next_angle  # ���µ�ǰ�Ƕ�
        print(f"[Gripper]: Step completed. Current angle: {current_gripper_angle:.2f}rad")
        # ����Ƿ��Ѵﵽ����
        if current_gripper_angle == gripper_open_angle:
            print("[Gripper]: Reached maximum open angle")
        elif current_gripper_angle == gripper_close_angle:
            print("[Gripper]: Reached maximum close angle")
    
    return success

def move_to_home(ser):
    global current_x, current_y, current_z, current_rotation
    
    print("\n[Operation]: Returning to custom home position (X=50.0, Y=0.0, Z=50.0)")
    
    success = send_command(ser, {
        "T": 1041,  # CMD_XYZT_DIRECT_CTRL
        "x": 50.0,
        "y": 0.0,
        "z": 50.0,
        "t": current_gripper_angle  # ���ֵ�ǰ��צ�Ƕ�
    }, wait_for_completion=True)
    
    if success:
        current_x = 50.0        
        current_y = 0.0         
        current_z = 50.0        
        current_rotation = 0.0   
        
        print("[Operation]: Custom home position command sent")
        print(f"[Position]: X={current_x}, Y={current_y}, Z={current_z}, Rotation={current_rotation}, Gripper={current_gripper_angle:.2f}rad")
    
    return success

def get_current_position(ser):
    """Get current position"""
    print("[System]: Requesting current position...")
    
    success = send_command(ser, {"T": 105}, wait_for_completion=True)
    
    return success

def handle_redis_command(ser, command):
    """Handle Redis command and execute corresponding action"""
    command = command.upper()
    
    # �Ǽ�צָ�J001-J006, J009��
    if command == 'J001':
        print("[Redis] Executing: X+ (right)")
        move_arm(ser, 'x', 1)
    elif command == 'J002':
        print("[Redis] Executing: X- (left)")
        move_arm(ser, 'x', -1)
    elif command == 'J003':
        print("[Redis] Executing: Y+ (forward)")
        move_arm(ser, 'y', 1)
    elif command == 'J004':
        print("[Redis] Executing: Y- (backward)")
        move_arm(ser, 'y', -1)
    elif command == 'J005':
        print("[Redis] Executing: Z+ (up)")
        move_arm(ser, 'z', 1)
    elif command == 'J006':
        print("[Redis] Executing: Z- (down)")
        move_arm(ser, 'z', -1)
    # ��צ�ֲ�����ָ������޸ģ�
    elif command == 'J007':
        print("[Redis] Executing: Open gripper (step)")
        control_gripper_step(ser, 'open')
    elif command == 'J008':
        print("[Redis] Executing: Close gripper (step)")
        control_gripper_step(ser, 'close')
    elif command == 'J009':
        print("[Redis] Executing: Custom home position")
        move_to_home(ser)
    else:
        print(f"[Redis] Unknown command: {command}")

def redis_listener(ser):
    """Listen for Redis commands and execute them"""
    pubsub = redis_client.pubsub()
    pubsub.subscribe(REDIS_CHANNEL)
    
    print(f"[Redis] Listening for commands on channel '{REDIS_CHANNEL}'...")
    print(f"[Redis] Machine ID: {machine_id}")
    
    for message in pubsub.listen():
        if message['type'] == 'message':
            command = message['data'].decode('utf-8').strip()
            print(f"[Redis] Received command: {command}")
            handle_redis_command(ser, command)
            print_controls()

def main():
    """Main function"""
    print("[System]: Initializing robotic arm control (Gripper Step Control Mode)...")
    print("Note: J007/J008 will move gripper in steps until limit angles")
    print(f"[Config]: Redis Host: {REDIS_HOST}, Port: {REDIS_PORT}, Channel: {REDIS_CHANNEL}")
    print(f"[Config]: Machine ID: {machine_id}\n")
    
    # Initialize serial connection
    ser = init_serial()
    if not ser:
        print("[Error]: Failed to initialize serial port")
        return
    
    # Initialize Redis connection
    if not init_redis():
        print("[Error]: Failed to initialize Redis connection")
        ser.close()
        return
    
    print_controls()
    print("Redis control activated. J007 (open step) / J008 (close step) supported.")
    
    try:
        # Start Redis listener in a separate thread
        redis_thread = threading.Thread(target=redis_listener, args=(ser,), daemon=True)
        redis_thread.start()
        
        # Keep main thread alive
        while True:
            time.sleep(1)
                
    except KeyboardInterrupt:
        print("\n[System]: Received CTRL+C - Shutting down gracefully...")
    except Exception as e:
        print(f"[Error]: {e}")
    finally:
        if ser:
            ser.close()
            print("[System]: Serial port closed")
        if redis_client:
            redis_client.close()
            print("[System]: Redis connection closed")
        print("[System]: All resources released. Program exited.")

if __name__ == "__main__":
    main()
    
