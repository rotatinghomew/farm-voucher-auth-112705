"""本地核销服务的演练测试包。

在包初始化时把仓库根目录加入 sys.path，使
``python3 -I -m unittest discover -s tests``（隔离模式）也能导入 redeem。
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
