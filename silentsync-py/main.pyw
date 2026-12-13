"""启动入口（无控制台窗口，需用 pythonw 运行或双击 .bat）"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.gui import main  # noqa: E402

if __name__ == "__main__":
    main()
