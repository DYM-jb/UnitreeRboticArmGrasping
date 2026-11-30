import redis
import time
import subprocess
import atexit
import threading
import json
import os
from queue import Queue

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
                "subscribe_channel": "subscribe_channel"
            }
        }

def get_channel_name(base_channel, machine_id):
    """根据机器ID生成完整的频道名称"""
    if machine_id and machine_id != "auto":
        return f"{base_channel}_{machine_id}"
    return base_channel

# 加载Redis配置
redis_config = load_redis_config()
redis_host = redis_config["redis_host"]
redis_port = redis_config["redis_port"]
machine_id = redis_config.get("machine_id", "1")
channel = get_channel_name(redis_config["channels"]["subscribe_channel"], machine_id)

class RedisConnectionManager:
    """Redis连接管理器，负责维护连接状态和自动重连"""
    
    def __init__(self, host, port, channel):
        self.host = host
        self.port = port
        self.channel = channel
        self.redis_client = None
        self.pubsub = None
        self.connected = False
        self.connection_lock = threading.Lock()
        self.message_queue = Queue()
        self.stop_event = threading.Event()
        self.connection_thread = None
        
    def create_connection(self):
        """创建Redis连接"""
        try:
            client = redis.Redis(
                host=self.host, 
                port=self.port, 
                socket_timeout=2, 
                socket_connect_timeout=2,
                health_check_interval=30
            )
            client.ping()  # 测试连接
            return client, True
        except (redis.ConnectionError, redis.TimeoutError) as e:
            print(f"Redis连接失败: {str(e)}")
            return None, False
    
    def setup_subscription(self, client):
        """设置Redis订阅"""
        try:
            pubsub = client.pubsub()
            pubsub.subscribe(self.channel)
            pubsub.get_message()  # 清除初始消息
            return pubsub, True
        except redis.RedisError as e:
            print(f"Redis订阅失败: {str(e)}")
            return None, False
    
    def connection_monitor(self):
        """连接监控线程，持续监控连接状态并自动重连"""
        print("Redis连接监控线程启动")
        retry_count = 0
        
        while not self.stop_event.is_set():
            try:
                with self.connection_lock:
                    # 尝试创建连接
                    if not self.connected:
                        retry_count += 1
                        print(f"尝试连接Redis... (第{retry_count}次)")
                        client, success = self.create_connection()
                        
                        if success:
                            # 设置订阅
                            pubsub, sub_success = self.setup_subscription(client)
                            
                            if sub_success:
                                self.redis_client = client
                                self.pubsub = pubsub
                                self.connected = True
                                retry_count = 0  # 重置重试计数
                                print(f"Redis连接和订阅成功 - {time.strftime('%H:%M:%S')}")
                            else:
                                client.close()
                                print("Redis订阅设置失败")
                        else:
                            print(f"Redis连接失败，2秒后重试... (第{retry_count}次)")
                            time.sleep(2)
                            continue
                    
                    # 测试现有连接
                    if self.connected and self.redis_client:
                        try:
                            self.redis_client.ping()
                        except (redis.ConnectionError, redis.TimeoutError):
                            print(f"Redis连接断开，准备重连... - {time.strftime('%H:%M:%S')}")
                            self.cleanup_connection()
                
                # 短暂休眠
                time.sleep(0.5)
                
            except Exception as e:
                print(f"连接监控线程异常: {str(e)}")
                self.cleanup_connection()
                time.sleep(2)
    
    def cleanup_connection(self):
        """清理连接"""
        try:
            if self.pubsub:
                self.pubsub.close()
            if self.redis_client:
                self.redis_client.close()
        except Exception as e:
            print(f"清理连接时出错: {str(e)}")
        finally:
            self.redis_client = None
            self.pubsub = None
            self.connected = False
    
    def start_monitoring(self):
        """启动连接监控"""
        if self.connection_thread is None or not self.connection_thread.is_alive():
            self.stop_event.clear()
            self.connection_thread = threading.Thread(target=self.connection_monitor, daemon=True)
            self.connection_thread.start()
    
    def stop_monitoring(self):
        """停止连接监控"""
        self.stop_event.set()
        if self.connection_thread and self.connection_thread.is_alive():
            self.connection_thread.join(timeout=5)
        self.cleanup_connection()
    
    def publish_message(self, channel, message):
        """发布消息到Redis"""
        with self.connection_lock:
            if self.connected and self.redis_client:
                try:
                    result = self.redis_client.publish(channel, message)
                    if result > 0:
                        return True
                    else:
                        print(f"Redis发布消息但无订阅者: {channel}")
                        return False
                except (redis.ConnectionError, redis.TimeoutError) as e:
                    print(f"Redis发布失败: {str(e)}")
                    self.cleanup_connection()
                    return False
                except Exception as e:
                    print(f"Redis发布异常: {str(e)}")
                    return False
            else:
                print(f"Redis未连接，无法发布消息: {channel}")
                return False
    
    def get_message(self):
        """获取Redis消息"""
        with self.connection_lock:
            if self.connected and self.pubsub:
                try:
                    message = self.pubsub.get_message(timeout=0.001)
                    return message
                except (redis.ConnectionError, redis.TimeoutError) as e:
                    print(f"Redis获取消息失败: {str(e)}")
                    self.cleanup_connection()
                    return None
                except Exception as e:
                    print(f"Redis获取消息异常: {str(e)}")
                    return None
            else:
                return None

# 创建全局Redis连接管理器
redis_manager = RedisConnectionManager(redis_host, redis_port, channel)
redis_manager.start_monitoring()

# 不再需要UDP设置，只使用Redis

class UserInterface:
    def __init__(self):
        # 新增的控制进程管理
        self.processes_wanjuqiang = {}  # 玩具枪进程
        self.processes_gensui = {}      # 跟随进程
        self.processes_jixiebi = {}     # 机械臂进程
        self.processes_yuyin = {}       # 语音进程
        
        # 使用全局Redis连接管理器
        self.redis_manager = redis_manager
        

    # 新增的控制进程管理函数
    def start_script_wanjuqiang(self, script_name):
        """启动玩具枪脚本"""
        if script_name in self.processes_wanjuqiang:
            self.stop_script_wanjuqiang(script_name)
        try:
            process = subprocess.Popen(
                ["python3", script_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            self.processes_wanjuqiang[script_name] = process
            print(f"已启动玩具枪脚本: {script_name}")
        except Exception as e:
            print(f"启动玩具枪脚本失败: {str(e)}")

    def stop_script_wanjuqiang(self, script_name):
        """停止玩具枪脚本"""
        if script_name in self.processes_wanjuqiang:
            p = self.processes_wanjuqiang[script_name]
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                    print(f"已停止玩具枪脚本: {script_name}")
                except subprocess.TimeoutExpired:
                    p.kill()
                    print(f"强制停止玩具枪脚本: {script_name}")
            del self.processes_wanjuqiang[script_name]

    def start_script_gensui(self, script_name):
        """启动跟随脚本"""
        if script_name in self.processes_gensui:
            self.stop_script_gensui(script_name)
        try:
            process = subprocess.Popen(
                ["python3", script_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            self.processes_gensui[script_name] = process
            print(f"已启动跟随脚本: {script_name}")
        except Exception as e:
            print(f"启动跟随脚本失败: {str(e)}")

    def stop_script_gensui(self, script_name):
        """停止跟随脚本"""
        if script_name in self.processes_gensui:
            p = self.processes_gensui[script_name]
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                    print(f"已停止跟随脚本: {script_name}")
                except subprocess.TimeoutExpired:
                    p.kill()
                    print(f"强制停止跟随脚本: {script_name}")
            del self.processes_gensui[script_name]

    def start_script_jixiebi(self, script_name):
        """启动机械臂脚本"""
        if script_name in self.processes_jixiebi:
            self.stop_script_jixiebi(script_name)
        try:
            process = subprocess.Popen(
                ["python3", script_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            self.processes_jixiebi[script_name] = process
            print(f"已启动机械臂脚本: {script_name}")
        except Exception as e:
            print(f"启动机械臂脚本失败: {str(e)}")

    def stop_script_jixiebi(self, script_name):
        """停止机械臂脚本"""
        if script_name in self.processes_jixiebi:
            p = self.processes_jixiebi[script_name]
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                    print(f"已停止机械臂脚本: {script_name}")
                except subprocess.TimeoutExpired:
                    p.kill()
                    print(f"强制停止机械臂脚本: {script_name}")
            del self.processes_jixiebi[script_name]

    def start_script_yuyin(self, script_name):
        """启动语音脚本"""
        if script_name in self.processes_yuyin:
            self.stop_script_yuyin(script_name)
        try:
            process = subprocess.Popen(
                ["python3", script_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            self.processes_yuyin[script_name] = process
            print(f"已启动语音脚本: {script_name}")
        except Exception as e:
            print(f"启动语音脚本失败: {str(e)}")

    def stop_script_yuyin(self, script_name):
        """停止语音脚本"""
        if script_name in self.processes_yuyin:
            p = self.processes_yuyin[script_name]
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                    print(f"已停止语音脚本: {script_name}")
                except subprocess.TimeoutExpired:
                    p.kill()
                    print(f"强制停止语音脚本: {script_name}")
            del self.processes_yuyin[script_name]

    def cleanup_all_control_processes(self):
        """清理所有控制进程"""
        # 清理玩具枪进程
        for script_name in list(self.processes_wanjuqiang.keys()):
            self.stop_script_wanjuqiang(script_name)
        
        # 清理跟随进程
        for script_name in list(self.processes_gensui.keys()):
            self.stop_script_gensui(script_name)
        
        # 清理机械臂进程
        for script_name in list(self.processes_jixiebi.keys()):
            self.stop_script_jixiebi(script_name)
        
        # 清理语音进程
        for script_name in list(self.processes_yuyin.keys()):
            self.stop_script_yuyin(script_name)
        
        print("所有控制进程已清理")

# 添加字符串命令处理函数
def handle_string_command(command_str, ui):
    """处理字符串命令（如 Wstart, Gstart 等）"""
    script_path = "/home/unitree/zulin/"
    
    if command_str == 'Wstart':
        ui.start_script_wanjuqiang(f"{script_path}wanjuqiang.py")
    elif command_str == 'Wstop':
        ui.stop_script_wanjuqiang(f"{script_path}wanjuqiang.py")
    elif command_str == 'Gstart':
        ui.start_script_gensui(f"{script_path}gensui.py")
    elif command_str == 'Gstop':
        ui.stop_script_gensui(f"{script_path}gensui.py")
    elif command_str == 'Jstart':
        ui.start_script_jixiebi(f"{script_path}jixiebi.py")
    elif command_str == 'Jstop':
        ui.stop_script_jixiebi(f"{script_path}jixiebi.py")
    elif command_str == 'Ystart':
        ui.start_script_yuyin(f"{script_path}yuyin.py")
    elif command_str == 'Ystop':
        ui.stop_script_yuyin(f"{script_path}yuyin.py")
    elif command_str == 'Ystart_simple':
        ui.start_script_yuyin(f"{script_path}yuyin_simple.py")
    elif command_str == 'Ystop_simple':
        ui.stop_script_yuyin(f"{script_path}yuyin_simple.py")
    else:
        print(f"未知的字符串命令: {command_str}")

# 不再需要UDP消息处理函数，只使用Redis

if __name__ == "__main__":
    print("启动控制进程管理器...")
    
    ui = UserInterface()
    
    # 注册程序退出时的清理函数
    def cleanup_on_exit():
        print("程序退出，正在清理资源...")
        redis_manager.stop_monitoring()
        ui.cleanup_all_control_processes()
        print("清理完成")
    
    atexit.register(cleanup_on_exit)
    
    # 添加连接状态监控计数器
    connection_status_counter = 0
    
    while True:
        # 连接状态监控（每1000次循环检查一次）
        connection_status_counter += 1
        if connection_status_counter >= 1000:
            timestamp = time.strftime('%H:%M:%S')
            redis_status = "已连接" if redis_manager.connected else "断开"
            print(f"连接状态监控 [{timestamp}] - Redis: {redis_status}")
            connection_status_counter = 0
        
        # 处理Redis消息
        message = redis_manager.get_message()
        if message and message['type'] == 'message':
            try:
                channel = message['channel'].decode('utf-8')
                data = message['data'].decode('utf-8')
                
                # 直接处理接收到的命令
                if data in ['Wstart', 'Wstop', 'Gstart', 'Gstop', 'Jstart', 'Jstop', 'Ystart', 'Ystop']:
                    handle_string_command(data, ui)
                else:
                    print(f"Redis收到未知命令: {data}")
                            
            except Exception as e:
                print(f"处理Redis消息时出错: {str(e)}")
        
        # 短暂休眠以减少CPU使用
        time.sleep(0.01)
