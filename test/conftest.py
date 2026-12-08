"""实验四测试总夹具：把被测项目 ``project/`` 加进 ``sys.path``。

实验四的测试代码放在 ``实验4/test/``（与源码目录 ``实验4/project/`` 平级），
因此需要显式把 ``project`` 放进 ``sys.path``，否则 ``import waimai`` 失败。
在 ``实验4/project`` 目录下运行 ``python -m pytest ..\\test`` 时同样生效。
"""

from __future__ import annotations

import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1] / "project"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
