"""First installation: a page in the owner's browser instead of questions in a terminal.

``install.sh`` on Linux and a Mac, or the installer for Windows, puts Aegia into ``~/.aegia``;
``bring.py`` adds Hermes and builds the environment; ``python -m aegia_plugin.install`` then asks for a bot, a model and a spend ceiling, offers to bring things over from an
existing Hermes, writes the home and starts Aegia: two systemd services on Linux, ``keeper.py`` on a Mac and on Windows.
"""
