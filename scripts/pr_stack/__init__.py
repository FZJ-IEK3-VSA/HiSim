"""The rules for working with a stack of pull requests, as commands: ``python -m scripts.pr_stack <command>``.

Each rule is one module with one command, so that a person or an agent runs it instead of remembering it. Run
``python -m scripts.pr_stack --help`` for the list. ``scripts/pr_stack_roller.py`` holds the commands ``status`` and
``roll``, which keep a stack moving through the CI.
"""
