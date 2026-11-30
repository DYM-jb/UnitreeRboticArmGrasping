import redis
import time

def listen_to_nav_channel(host='192.168.1.188', port=6379, db=0, channel='nav_channel'):
    try:
        # 连接到Redis服务器
        r = redis.Redis(host=host, port=port, db=db)
        
        # 创建订阅对象
        pubsub = r.pubsub()
        
        # 订阅指定频道
        pubsub.subscribe(channel)
        print(f"已连接到Redis服务器 {host}:{port}，正在监听频道 {channel} ...")
        print("按Ctrl+C停止监听")
        
        # 循环监听消息
        for message in pubsub.listen():
            # 过滤掉订阅确认消息
            if message['type'] == 'message':
                channel = message['channel'].decode('utf-8')
                data = message['data'].decode('utf-8')
                print(f"收到消息 - 频道: {channel}, 内容: {data}")
                
    except redis.ConnectionError:
        print(f"无法连接到Redis服务器 {host}:{port}，请检查服务器是否可用")
    except KeyboardInterrupt:
        print("\n用户中断，停止监听")
    except Exception as e:
        print(f"发生错误: {str(e)}")

if __name__ == "__main__":
    # 可以在这里修改Redis连接参数
    listen_to_nav_channel(
        host='g1-redis.local',
        port=6379,
        channel='192.168.1.121_channel'
    )
    