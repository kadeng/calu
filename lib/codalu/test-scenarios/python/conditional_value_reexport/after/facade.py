from store import local, disk, remote
if flag:
    send = local
else:
    send = remote
