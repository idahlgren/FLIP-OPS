#!/bin/bash
# Double click to open your email settings in TextEdit.
cd "$HOME/FLIP-OPS" || exit 1
open -a TextEdit local_settings.env
