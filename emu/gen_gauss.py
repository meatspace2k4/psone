#!/usr/bin/env python3
"""Print the SPU Gaussian table (from bootsound/render.py) as a C initializer list."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'bootsound'))
import render  # noqa: E402

g = render.load_gauss()
for i in range(0, 512, 8):
    print(', '.join(str(x) for x in g[i:i + 8]) + ',')
