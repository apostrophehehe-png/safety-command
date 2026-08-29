"""Reset the object-storage mirror of ppe.pt to empty bytes and remove the local file, so the
app returns to the 'model not installed' mock state even after a backend restart."""
import sys
from pathlib import Path

sys.path.insert(0, "/app/backend")
import server  # noqa: E402

server.init_storage()
res = server.put_object(f"{server.APP_NAME}/models/ppe.pt", b"", "application/octet-stream")
local = Path(server.MODEL_PATH)
if local.exists():
    local.unlink()
print("storage reset:", res, "| local exists:", local.exists())
