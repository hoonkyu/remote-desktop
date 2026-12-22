from pathlib import Path

class GLib:
    class UserDirectory:
        DIRECTORY_DOWNLOAD = "Downloads"

    @staticmethod
    def get_user_special_dir(name):
        return str(Path.home() / name)
