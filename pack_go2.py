import os, shutil

SRC = r"C:\Users\99131\WorkBuddy\2026-11-18-10-26-34"
DST = r"C:\Users\99131\WorkBuddy\2026-11-19-13-40-53\GO2机器人联合控制台"

if os.path.exists(DST):
    shutil.rmtree(DST)
os.makedirs(DST)

SKIP_DIRS = {'.venv', '.venv312', '__pycache__', '.workbuddy', '.git', '.tmp_extract', 'node_modules'}

def ignore_dirs(dir, names):
    return {n for n in names if n in SKIP_DIRS}

count = 0
size = 0
for item in os.listdir(SRC):
    if item in SKIP_DIRS:   # 顶层就跳过 venv/缓存/git 等
        continue
    s = os.path.join(SRC, item)
    d = os.path.join(DST, item)
    if os.path.isdir(s):
        shutil.copytree(s, d, ignore=ignore_dirs)
        for dp, _, fs in os.walk(d):
            for f in fs:
                count += 1
                size += os.path.getsize(os.path.join(dp, f))
    else:
        shutil.copy2(s, d)
        count += 1
        size += os.path.getsize(s)

print(f"打包完成: {count} 文件, {size/1024/1024:.2f} MB")
print("目标:", DST)
