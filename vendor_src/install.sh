#!/bin/bash

if [ $# -eq 0 ]; then
    echo "使用方法: ./install.sh <machine_id>"
    exit 1
fi

MACHINE_ID=$1

sed -i "s/\"machine_id\": \"[0-9]*\"/\"machine_id\": \"$MACHINE_ID\"/" redis_config.json

echo "machine_id 已更新为: $MACHINE_ID"

sudo cp  subscribe.service /etc/systemd/system
sudo chmod 777 /etc/systemd/system/subscribe.service

sudo systemctl daemon-reload
sudo systemctl enable subscribe.service
sudo systemctl start subscribe.service

