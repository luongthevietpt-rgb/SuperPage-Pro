"""In ra số phiên bản SuperPage Pro (đọc từ core/version.py) – dùng trong Tao_file_EXE.bat."""
import os
import re

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "core", "version.py"), encoding="utf-8").read()
print(re.search(r'VERSION = "([^"]+)"', src).group(1))
