"""PLE protocol entry point. Runtime never loads evaluation or test modules."""

import taskbridge
from harness import solve

if __name__ == "__main__":
    taskbridge.run(solve)
