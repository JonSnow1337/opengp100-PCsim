"""GP-100 simulator front end and tools (the firmware itself runs in the C library, see ../c)."""
import sys

sys.dont_write_bytecode = True      # the sim imports the repo's app modules; never leave files in the repo
