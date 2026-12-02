from everything3Pipe import Everything3Pipe

try:
    ev = Everything3Pipe().connect()
except Everything3Error as e:
    print(f"Failed to init: {e}")
    print(
        "Ist die Everything-Anwendung gestartet und der IPC-Pipe-Server aktiv."
    )
    ev = None

if ev.is_db_loaded():
    print("DB loaded, but indexer my be running.")
else:
    print("DB not loaded")
