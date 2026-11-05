# -*- coding: utf-8 -*-
import os
import sys

# どのフォルダから起動しても mesh / sim を読めるようにする
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from sim.viz.server import main  # noqa: E402

main()
