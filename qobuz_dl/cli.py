import configparser
import logging
import glob
import os
import sys

from qobuz_dl.bundle import Bundle
from qobuz_dl.color import GREEN, RED, YELLOW
from qobuz_dl.commands import qobuz_dl_args
from qobuz_dl.convert import convert_paths
from qobuz_dl.core import QobuzDL
from qobuz_dl.downloader import DEFAULT_FOLDER, DEFAULT_TRACK
from qobuz_dl.exceptions import (
    AuthenticationError,
    IneligibleError,
    InvalidAppIdError,
    InvalidAppSecretError,
)
from qobuz_dl.oauth import get_code_from_browser
from qobuz_dl.qopy import exchange_oauth_code
from qobuz_dl.verify import verify_paths

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
)

if os.name == "nt":
    OS_CONFIG = os.environ.get("APPDATA")
else:
    OS_CONFIG = os.path.join(os.environ["HOME"], ".config")

CONFIG_PATH = os.path.join(OS_CONFIG, "qobuz-dl")
CONFIG_FILE = os.path.join(CONFIG_PATH, "config.ini")
QOBUZ_DB = os.path.join(CONFIG_PATH, "qobuz_dl.db")


def _write_config(config, config_file):
    # The config holds the login token: only the owner may read it
    tmp_file = config_file + ".tmp"
    fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.chmod(tmp_file, 0o600)
        config.write(f)
    os.replace(tmp_file, config_file)


def _login(config_file):
    """Log in with the browser and save the token to the config file."""
    logging.info(f"{YELLOW}Getting tokens. Please wait...")
    bundle = Bundle()
    app_id = str(bundle.get_app_id())
    code = get_code_from_browser(app_id)
    token = exchange_oauth_code(code, app_id, bundle.get_private_key())

    config = configparser.ConfigParser(interpolation=None)
    config.read(config_file)
    config["DEFAULT"]["user_auth_token"] = token
    config["DEFAULT"]["app_id"] = app_id
    config["DEFAULT"]["secrets"] = ",".join(bundle.get_secrets().values())
    # Leftovers of the old login, which Qobuz no longer accepts
    config.remove_option("DEFAULT", "email")
    config.remove_option("DEFAULT", "password")
    _write_config(config, config_file)
    logging.info(f"{GREEN}Login saved.")


def _show_config():
    print(f"Configuration: {CONFIG_FILE}\nDatabase: {QOBUZ_DB}\n---")
    config = configparser.ConfigParser(interpolation=None)
    config.read(CONFIG_FILE)
    for key, value in config["DEFAULT"].items():
        if key in ("user_auth_token", "password", "secrets") and value:
            value = "<hidden>"
        print(f"{key} = {value}")


def _reset_config(config_file):
    logging.info(f"{YELLOW}Creating config file: {config_file}")
    config = configparser.ConfigParser(interpolation=None)
    config["DEFAULT"]["default_folder"] = (
        input("Folder for downloads (leave empty for default 'Qobuz Downloads')\n- ")
        or "Qobuz Downloads"
    )
    config["DEFAULT"]["default_quality"] = (
        input(
            "Download quality (5, 6, 7, 27) "
            "[320, LOSSLESS, 24B <96KHZ, 24B >96KHZ]"
            "\n(leave empty for default '6')\n- "
        )
        or "6"
    )
    config["DEFAULT"]["default_limit"] = "20"
    config["DEFAULT"]["no_m3u"] = "false"
    config["DEFAULT"]["albums_only"] = "false"
    config["DEFAULT"]["no_fallback"] = "false"
    config["DEFAULT"]["og_cover"] = "false"
    config["DEFAULT"]["embed_art"] = "true"
    config["DEFAULT"]["no_cover"] = "false"
    # Existing files are skipped anyway. The ID database would also block
    # releases whose files are incomplete or gone.
    config["DEFAULT"]["no_database"] = "true"
    config["DEFAULT"]["folder_format"] = DEFAULT_FOLDER
    config["DEFAULT"]["track_format"] = DEFAULT_TRACK
    config["DEFAULT"]["smart_discography"] = "false"
    config["DEFAULT"]["convert_alac"] = "false"
    # empty: next to the download folder, with " ALAC" added to its name
    config["DEFAULT"]["alac_folder"] = ""
    _write_config(config, config_file)
    logging.info(
        f"{GREEN}Config file updated. Edit more options in {config_file}"
        "\nso you don't have to call custom flags every time you run "
        "a qobuz-dl command."
    )
    _login(config_file)


def _remove_leftovers(directory):
    directory = os.path.join(directory, "**", ".*.tmp")
    for i in glob.glob(directory, recursive=True):
        try:
            os.remove(i)
        except:  # noqa
            pass


def _handle_commands(qobuz, arguments):
    try:
        if arguments.command == "dl":
            qobuz.download_list_of_urls(arguments.SOURCE)
        elif arguments.command == "lucky":
            query = " ".join(arguments.QUERY)
            qobuz.lucky_type = arguments.type
            qobuz.lucky_limit = arguments.number
            qobuz.lucky_mode(query)
        else:
            qobuz.interactive_limit = arguments.limit
            qobuz.interactive()

    except KeyboardInterrupt:
        logging.info(
            f"{RED}Interrupted by user\n{YELLOW}Already downloaded items will "
            "be skipped if you try to download the same releases again."
        )

    finally:
        _remove_leftovers(qobuz.directory)


def _initial_checks():
    """Return True if this run created the config file (and logged in)."""
    created = False
    if not os.path.isdir(CONFIG_PATH) or not os.path.isfile(CONFIG_FILE):
        os.makedirs(CONFIG_PATH, exist_ok=True)
        _reset_config(CONFIG_FILE)
        created = True

    if len(sys.argv) < 2:
        sys.exit(qobuz_dl_args().print_help())

    return created


def main():
    try:
        _run()
    except (
        AuthenticationError,
        IneligibleError,
        InvalidAppIdError,
        InvalidAppSecretError,
    ) as error:
        sys.exit(f"{RED}{error}")


def _run():
    just_logged_in = _initial_checks()

    config = configparser.ConfigParser(interpolation=None)
    config.read(CONFIG_FILE)

    try:
        default_folder = config["DEFAULT"]["default_folder"]
        default_limit = config["DEFAULT"]["default_limit"]
        default_quality = config["DEFAULT"]["default_quality"]
        no_m3u = config.getboolean("DEFAULT", "no_m3u")
        albums_only = config.getboolean("DEFAULT", "albums_only")
        no_fallback = config.getboolean("DEFAULT", "no_fallback")
        og_cover = config.getboolean("DEFAULT", "og_cover")
        embed_art = config.getboolean("DEFAULT", "embed_art")
        no_cover = config.getboolean("DEFAULT", "no_cover")
        no_database = config.getboolean("DEFAULT", "no_database")
        smart_discography = config.getboolean("DEFAULT", "smart_discography")
        # not in config files of older versions
        convert_alac = config.getboolean("DEFAULT", "convert_alac", fallback=False)
        alac_folder = config["DEFAULT"].get("alac_folder", "")
        folder_format = config["DEFAULT"]["folder_format"]
        track_format = config["DEFAULT"]["track_format"]

        arguments = qobuz_dl_args(
            default_quality, default_limit, default_folder, alac_folder
        ).parse_args()
    except (KeyError, UnicodeDecodeError, configparser.Error) as error:
        arguments = qobuz_dl_args().parse_args()
        if not arguments.reset:
            sys.exit(
                f"{RED}Your config file is corrupted: {error}! "
                "Run 'qobuz-dl -r' to fix this."
            )

    if arguments.reset:
        sys.exit(_reset_config(CONFIG_FILE))

    if arguments.show_config:
        sys.exit(_show_config())

    if arguments.purge:
        try:
            os.remove(QOBUZ_DB)
        except FileNotFoundError:
            pass
        sys.exit(f"{GREEN}The database was deleted.")

    if arguments.command in ("verify", "convert"):
        try:
            if arguments.command == "verify":
                success = verify_paths(arguments.PATH, arguments.add_md5)
            else:
                success = convert_paths(
                    arguments.PATH, arguments.output, default_folder
                )
            sys.exit(0 if success else 1)
        except KeyboardInterrupt:
            sys.exit(f"{RED}Interrupted by user")

    if arguments.command == "oauth":
        if not just_logged_in:
            _login(CONFIG_FILE)
        return

    if not config["DEFAULT"].get("user_auth_token"):
        _login(CONFIG_FILE)
        config.read(CONFIG_FILE)

    token = config["DEFAULT"]["user_auth_token"]
    app_id = config["DEFAULT"]["app_id"]
    secrets = [s for s in config["DEFAULT"]["secrets"].split(",") if s]

    qobuz = QobuzDL(
        arguments.directory,
        arguments.quality,
        arguments.embed_art or embed_art,
        ignore_singles_eps=arguments.albums_only or albums_only,
        no_m3u_for_playlists=arguments.no_m3u or no_m3u,
        quality_fallback=not arguments.no_fallback or not no_fallback,
        cover_og_quality=arguments.og_cover or og_cover,
        no_cover=arguments.no_cover or no_cover,
        downloads_db=None if no_database or arguments.no_db else QOBUZ_DB,
        folder_format=arguments.folder_format or folder_format,
        track_format=arguments.track_format or track_format,
        smart_discography=arguments.smart_discography or smart_discography,
        convert_alac=arguments.alac or convert_alac,
        alac_directory=alac_folder,
    )
    qobuz.initialize_client(token, app_id, secrets)

    _handle_commands(qobuz, arguments)


if __name__ == "__main__":
    sys.exit(main())
