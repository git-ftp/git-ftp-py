"""git-ftp: deploy a Git repository over FTP, FTPS, FTPES or SFTP.

Where things are, from the command line down to the wire:

- ``cli``        argv handling, one ``cmd_*`` module per action, exit codes
- ``session``    resolves options, environment, ``config`` and ``auth`` for a run
- ``deploy``     init, push and catchup; ``changeset`` decides what to sync, using
                 ``include`` and ``ignore``
- ``pull``       download and pull; ``snapshot`` creates a repository from a remote;
                 both use the ``mirror`` engine
- ``transfer``   the worker pool that runs uploads, deletes and downloads in parallel
- ``transport``  the connection interface, with FTP(S) on libcurl and SFTP on paramiko

``gitrepo`` is the only module that runs git; ``output`` prints all messages.
"""

from gitftp.version import __version__ as __version__

__all__ = ["__version__"]
