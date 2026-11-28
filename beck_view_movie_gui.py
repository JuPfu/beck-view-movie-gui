"""Beck-View-Movie GUI - Oberfläche zum Starten und Stoppen von Beck-View-Movie.

tkinter/ttk mit optionalem Theme aus dem Paket ttkthemes (pip install ttkthemes).
Der Subprozess wird in einem Hintergrund-Thread gelesen, die Ausgabe gelangt
über eine Queue in die GUI.

Darstellung: Menü "Darstellung" -> Automatisch (folgt dem System), Hell, Dunkel.
Im Modus "Automatisch" wird der Dark-Mode von macOS, Windows und Linux
(GNOME/KDE) erkannt und das Theme bei Änderung zur Laufzeit umgeschaltet.
"""

import io
import json
import platform
import queue
import re
import signal
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

try:
    from ttkthemes import ThemedTk  # pip install ttkthemes
except ImportError:  # GUI läuft auch ohne das Paket (dann mit Standard-Theme)
    ThemedTk = None

# Themes aus ttkthemes. Weitere Kandidaten:
#   hell:   "arc", "breeze", "adapta", "yaru", "plastik", "clearlooks", "blue"
#   dunkel: "equilux", "black", "radiance"
LIGHT_THEME = "blue"
DARK_THEME = "equilux"

THEME_MODES = ("auto", "light", "dark")
THEME_POLL_MS = 10_000  # so oft wird im Modus "Automatisch" das System abgefragt
# Gleiche Datei wie Beck-View-GUI: die Wahl von hell/dunkel gilt für beide Programme
SETTINGS_FILE = Path.home() / ".beck_view_movie_gui.json"

APP_DIR = Path(__file__).resolve().parent
BECK_VIEW_FONT = ("Helvetica", 14)
IS_WINDOWS = platform.system() == "Windows"

BECK_VIEW_MOVIE_PATH = Path.home().joinpath(
    "PycharmProjects",
    "beck-view-movie",
    "assemble-film.cmd" if IS_WINDOWS else "beck-view-movie",
)
DEFAULT_DIR = Path("~", "Filme").expanduser()

# Muster, mit dem die GUI vor dem Start prüft, ob im Eingabeverzeichnis Bilder liegen.
# Bei Bedarf an das Muster anpassen, mit dem Beck-View-Movie seine Einzelbilder sucht.
FRAME_PATTERN = "*.png"


# ---------------------------------------------------------------------- settings
def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass  # Einstellungen sind nicht kritisch


# ------------------------------------------------------------ dark mode detection
def _run(command: list[str]) -> str:
    """Führt ein Kommando aus und liefert stdout (klein geschrieben) oder ''."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip().lower()


def detect_system_dark_mode() -> bool:
    """True, wenn das Betriebssystem aktuell den dunklen Modus verwendet.

    macOS:   `defaults read -g AppleInterfaceStyle` liefert "Dark" (sonst Fehler/leer).
             Das gilt auch für die Einstellung "Automatisch" (Dunkel ab Abend).
    Windows: Registry HKCU\\...\\Themes\\Personalize\\AppsUseLightTheme (0 = dunkel).
    Linux:   GNOME/GTK per gsettings (color-scheme, sonst Namen des GTK-Themes),
             KDE Plasma per kreadconfig (Name des Farbschemas).
    Lässt sich nichts ermitteln, wird "hell" angenommen.
    """
    system = platform.system()

    if system == "Darwin":
        return _run(["defaults", "read", "-g", "AppleInterfaceStyle"]) == "dark"

    if system == "Windows":
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            return False

    # Linux / BSD
    scheme = _run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"])
    if "prefer-dark" in scheme:
        return True
    if "prefer-light" in scheme:
        return False
    gtk_theme = _run(["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"])
    if gtk_theme:
        return "dark" in gtk_theme
    for tool in ("kreadconfig6", "kreadconfig5"):
        color_scheme = _run([tool, "--group", "General", "--key", "ColorScheme"])
        if color_scheme:
            return "dark" in color_scheme
    return False


def resolve_theme_name(mode: str) -> str:
    if mode == "dark":
        return DARK_THEME
    if mode == "light":
        return LIGHT_THEME
    return DARK_THEME if detect_system_dark_mode() else LIGHT_THEME


# ------------------------------------------------------------------------ helpers
BaseWindow = ThemedTk if ThemedTk is not None else tk.Tk


def find_asset(name: str) -> Path | None:
    """Sucht eine Ressource (Logo, Icon) neben dem Skript und im aktuellen Arbeitsverzeichnis."""
    for folder in (APP_DIR, Path.cwd()):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def themed_text_colors() -> dict:
    """Farben für klassische tk-Widgets (Text), damit sie zum aktiven ttk-Theme passen."""
    style = ttk.Style()
    background = style.lookup("TEntry", "fieldbackground") or style.lookup("TFrame", "background") or "white"
    foreground = style.lookup("TEntry", "foreground") or style.lookup("TLabel", "foreground") or "black"
    return {"background": background, "foreground": foreground, "insertbackground": foreground}


class ToolTip:
    """Einfacher Tooltip für beliebige Widgets."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self.tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def show(self, _event=None):
        if self.tip:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        # Außen ein Rahmen (1 px Rand), innen ein Label mit Abstand zum Rand.
        # Der Abstand wird in Millimetern angegeben und so von Tk passend zur
        # Bildschirmauflösung umgerechnet.
        pad_x = round(self.widget.winfo_fpixels("4m"))
        pad_y = round(self.widget.winfo_fpixels("2.5m"))
        border = tk.Frame(self.tip, background="black", padx=1, pady=1)
        border.pack()
        tk.Label(border, text=self.text, justify="left", background="#ffffe0",
                 foreground="black", font=("Helvetica", 11), wraplength=420,
                 borderwidth=0).pack(padx=0, pady=0, ipadx=pad_x, ipady=pad_y)

    def hide(self, _event=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


class FrameInputDirectory(ttk.Labelframe):
    def __init__(self, master):
        super().__init__(master, text="Ordner mit digitalisierten Bildern auswählen",
                         borderwidth=3, relief=tk.SOLID)

        self.path_var = tk.StringVar(value=str(DEFAULT_DIR))

        self.directory_label = ttk.Label(self, text="Verzeichnis", font=BECK_VIEW_FONT)
        self.directory_label.grid(row=0, column=0, padx=10, pady=10, sticky=tk.EW)

        self.directory_path = ttk.Entry(self, font=BECK_VIEW_FONT, takefocus=False,
                                        textvariable=self.path_var, state="readonly")
        self.directory_path.grid(row=0, column=1, pady=10, sticky=tk.EW)

        self.directory_button = ttk.Button(self, text="Auswählen",
                                           style="beck-view-movie-gui.TButton",
                                           command=self.directory_button_callback)
        self.directory_button.grid(row=0, column=2, padx=10)
        ToolTip(self.directory_button,
                "Öffnet den Dialog zur Auswahl des Ordners, in dem sich digitalisierte Bilder befinden.")

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)

    def directory_button_callback(self):
        initial = self.path_var.get()
        if not Path(initial).is_dir():
            initial = str(DEFAULT_DIR if DEFAULT_DIR.is_dir() else Path.home())
        path = filedialog.askdirectory(title="Verzeichnis mit digitalisierten Bildern",
                                       initialdir=initial, mustexist=True)
        if path:  # Abbruch des Dialogs lässt den bisherigen Wert unverändert
            self.path_var.set(str(Path(path)))

    def get(self) -> str:
        return self.path_var.get()


class FrameOutputDirectory(ttk.Labelframe):
    DEFAULT_FILENAME = "beck-view-movie"

    def __init__(self, master):
        super().__init__(master, text="Name und Ausgabeverzeichnis für den generierten Film festlegen",
                         borderwidth=3, relief=tk.SOLID)

        self.filename_var = tk.StringVar(value=self.DEFAULT_FILENAME)
        self.path_var = tk.StringVar(value=str(DEFAULT_DIR))

        self.filename_label = ttk.Label(self, text="Dateiname", font=BECK_VIEW_FONT)
        self.filename_label.grid(row=0, column=0, padx=10, pady=10, sticky=tk.EW)
        self.filename_entry = ttk.Entry(self, textvariable=self.filename_var, font=BECK_VIEW_FONT)
        self.filename_entry.grid(row=0, column=1, pady=10, sticky=tk.EW)

        self.directory_label = ttk.Label(self, text="Verzeichnis", font=BECK_VIEW_FONT)
        self.directory_label.grid(row=1, column=0, padx=10, pady=10, sticky=tk.EW)
        self.directory_path = ttk.Entry(self, font=BECK_VIEW_FONT, takefocus=False,
                                        textvariable=self.path_var, state="readonly")
        self.directory_path.grid(row=1, column=1, pady=10, sticky=tk.EW)

        self.directory_button = ttk.Button(self, text="Auswählen",
                                           style="beck-view-movie-gui.TButton",
                                           command=self.directory_button_callback)
        self.directory_button.grid(row=1, column=2, padx=10)
        ToolTip(self.directory_button,
                "Öffnet den Dialog zur Auswahl des Ordners, in dem der generierte Film abgelegt wird.")

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)

    def directory_button_callback(self):
        initial = self.path_var.get()
        if not Path(initial).is_dir():
            initial = str(DEFAULT_DIR if DEFAULT_DIR.is_dir() else Path.home())
        path = filedialog.askdirectory(title="Ausgabeverzeichnis für den generierten Film festlegen",
                                       initialdir=initial, mustexist=False)
        if path:
            self.path_var.set(str(Path(path)))

    def get_filename(self) -> str:
        return self.filename_var.get().strip() or self.DEFAULT_FILENAME

    def get_path(self) -> str:
        return self.path_var.get()


class Preferences(ttk.Labelframe):
    FILM_WRAPPERS = ["mov", "mp4"]
    FILM_RESOLUTIONS = [
        "automatic",
        "1600 x 1200",
        "1920 x 1080",
        "2048 x 1536",
        "2592 x 1944",
        "3840 x 2160",
    ]
    QUALITIES = ["preview", "good", "better", "best"]
    TONEMAP_NONE = "kein Tone-Mapping"
    TONEMAP_PRESETS = [TONEMAP_NONE, "cinematic", "natural", "highlight", "soft", "vivid", "neutral"]

    def __init__(self, master):
        super().__init__(master, text="Einstellungen", borderwidth=3, relief=tk.SOLID)

        # Logo oben links (fehlt die Datei, läuft die GUI trotzdem)
        self.logo = None
        logo_file = find_asset("beck-view-movie-logo.png")
        if logo_file:
            self.logo = tk.PhotoImage(file=str(logo_file))  # Referenz halten, sonst wird das Bild gelöscht
            self.logo_label = ttk.Label(self, image=self.logo)
            self.logo_label.grid(row=0, column=0, rowspan=3, padx=10, pady=0, sticky=tk.EW)
        else:
            print("Logo 'beck-view-movie-logo.png' nicht gefunden "
                  f"(gesucht in {APP_DIR} und {Path.cwd()})", file=sys.stderr)

        # Spiegeln
        self.flip_vertical = tk.BooleanVar(value=True)
        self.flip_vertical_checkbutton = ttk.Checkbutton(
            self, text="An vertikaler Achse spiegeln",
            onvalue=True, offvalue=False, variable=self.flip_vertical,
            padding="5 10", style="beck-view-movie-gui.TCheckbutton")
        self.flip_vertical_checkbutton.grid(row=0, column=1, padx=(5, 0), pady=5, sticky=tk.W)
        ToolTip(self.flip_vertical_checkbutton,
                "Alle Bilder des Films an der vertikalen Bildachse spiegeln.")

        self.flip_horizontal = tk.BooleanVar(value=False)
        self.flip_horizontal_checkbutton = ttk.Checkbutton(
            self, text="An horizontaler Achse spiegeln",
            onvalue=True, offvalue=False, variable=self.flip_horizontal,
            padding="5 10", style="beck-view-movie-gui.TCheckbutton")
        self.flip_horizontal_checkbutton.grid(row=0, column=2, padx=(15, 0), pady=5, sticky=tk.W)
        ToolTip(self.flip_horizontal_checkbutton,
                "Alle Bilder des Films an der horizontalen Bildachse spiegeln.")

        # Panel mit Auswahlfeldern
        self.panel = ttk.Frame(self, borderwidth=0)
        self.panel.grid(row=1, column=1, rowspan=2, columnspan=4, sticky=tk.NSEW)

        # Ausgabeformat
        ttk.Label(self.panel, font=BECK_VIEW_FONT, text="Ausgabeformat (Wrapper)").grid(
            row=0, column=0, padx=10, pady=5, sticky=tk.EW)
        self.film_wrapper = ttk.Combobox(self.panel, font=BECK_VIEW_FONT,
                                         values=self.FILM_WRAPPERS, state="readonly")
        self.film_wrapper.grid(row=0, column=1, padx=(0, 10), pady=5, sticky=tk.EW)
        self.film_wrapper.current(1)
        ToolTip(self.film_wrapper,
                "Das Ausgabeformat ist eine Hülle um das interne Format des generierten Films.")

        # Auflösung
        ttk.Label(self.panel, font=BECK_VIEW_FONT, text="Auflösung").grid(
            row=1, column=0, padx=10, pady=5, sticky=tk.EW)
        self.film_resolution = ttk.Combobox(self.panel, font=BECK_VIEW_FONT,
                                            values=self.FILM_RESOLUTIONS, state="readonly")
        self.film_resolution.grid(row=1, column=1, padx=(0, 10), pady=5, sticky=tk.EW)
        self.film_resolution.current(0)
        ToolTip(self.film_resolution,
                "Auflösung in horizontaler und vertikaler Richtung. "
                "'automatic' ermittelt die Auflösung selbständig.")

        # Qualität
        ttk.Label(self.panel, font=BECK_VIEW_FONT, text="Qualität des Films").grid(
            row=0, column=2, padx=10, pady=5, sticky=tk.EW)
        self.quality = ttk.Combobox(self.panel, font=BECK_VIEW_FONT,
                                    values=self.QUALITIES, state="readonly")
        self.quality.grid(row=0, column=3, padx=(0, 10), pady=5, sticky=tk.EW)
        self.quality.current(3)
        ToolTip(self.quality,
                "Die Qualität des generierten Films. Der Aufwand der Erstellung wächst "
                "bei jeder Stufe von 'preview' bis 'best'.")

        # FPS
        self.fps_var = tk.IntVar(value=24)
        ttk.Label(self.panel, font=BECK_VIEW_FONT, text="FPS").grid(
            row=1, column=2, padx=(10, 0), pady=5, sticky=tk.EW)
        self.fps = ttk.Spinbox(self.panel, font=BECK_VIEW_FONT, from_=18, to=30,
                               textvariable=self.fps_var, state="readonly")
        self.fps.grid(row=1, column=3, padx=(0, 10), pady=10, sticky=tk.EW)
        ToolTip(self.fps, "Bilder pro Sekunde (FPS).\nWertebereich 18 bis 30.")

        # Tone-Mapping
        ttk.Label(self.panel, font=BECK_VIEW_FONT, text="Tone-Mapping").grid(
            row=2, column=0, padx=10, pady=10, sticky=tk.EW)
        self.film_tonemap = ttk.Combobox(self.panel, font=BECK_VIEW_FONT,
                                         values=self.TONEMAP_PRESETS, state="readonly")
        self.film_tonemap.grid(row=2, column=1, padx=(0, 10), pady=10, sticky=tk.EW)
        self.film_tonemap.current(0)
        ToolTip(self.film_tonemap,
                "Mit Tone Mapping oder Dynamikkompression wird die Kompression des Dynamikumfangs "
                "von Hochkontrastbildern (HDI) bezeichnet, also von digitalen Bildern mit hohem "
                "Helligkeitsumfang. Beim Tone Mapping wird der Kontrastumfang eines Hochkontrastbildes "
                "verringert, um es auf herkömmlichen Ausgabegeräten darstellen zu können.")

        for col, weight in enumerate((0, 0, 0, 2)):
            self.grid_columnconfigure(col, weight=weight)

    def comboboxes(self) -> tuple[ttk.Combobox, ...]:
        return self.film_wrapper, self.film_resolution, self.quality, self.film_tonemap


class SubprocessOutput(ttk.Labelframe):
    def __init__(self, master):
        super().__init__(master, text="Ausgabe `Beck-View-Movie`", borderwidth=3, relief=tk.SOLID)

        self.text_output = ScrolledText(self, height=10, font=BECK_VIEW_FONT, wrap=tk.WORD,
                                        takefocus=False, state="disabled",
                                        **themed_text_colors())
        self.text_output.grid(row=0, column=0, padx=10, pady=10, sticky=tk.NSEW)
        self._overwrite_last_line = False  # gesetzt, wenn zuletzt ein \r empfangen wurde

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

    _ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

    def append(self, text: str):
        """Hängt Text an. Ein Wagenrücklauf (\\r, wie ihn tqdm für den Fortschrittsbalken
        sendet) bewirkt, dass der nächste Text die aktuelle letzte Zeile ersetzt."""
        text = self._ANSI_ESCAPE.sub("", text).replace("\r\n", "\n")
        self.text_output.configure(state="normal")
        for part in re.split(r"(\r)", text):
            if part == "\r":
                self._overwrite_last_line = True
            elif part:
                if self._overwrite_last_line:
                    self.text_output.delete("end-1c linestart", "end-1c")
                    self._overwrite_last_line = False
                self.text_output.insert(tk.END, part)
        self.text_output.see(tk.END)
        self.text_output.configure(state="disabled")

    def refresh_colors(self):
        """Nach einem Theme-Wechsel: klassisches tk-Widget an das ttk-Theme anpassen."""
        self.text_output.configure(**themed_text_colors())


class MainMenu(tk.Menu):
    MODE_LABELS = (
        ("auto", "Automatisch (System folgen)"),
        ("light", "Hell"),
        ("dark", "Dunkel"),
    )

    def __init__(self, app: "Application"):
        super().__init__(app)
        self.app = app

        file_menu = tk.Menu(self, tearoff=False)
        file_menu.add_command(label="Neues Projekt")
        file_menu.add_command(label="Letzte Projekte")
        file_menu.add_command(label="Projekt schließen")
        file_menu.add_command(label="Alle Projekte schließen")
        file_menu.add_command(label="Projekt umbenennen")
        file_menu.add_separator()
        file_menu.add_command(label="Beenden", command=app.on_closing)
        self.add_cascade(label="Datei", menu=file_menu, underline=0)

        # Darstellung: ohne ttkthemes sind die Einträge deaktiviert
        view_menu = tk.Menu(self, tearoff=False)
        state = "normal" if ThemedTk is not None else "disabled"
        for mode, label in self.MODE_LABELS:
            view_menu.add_radiobutton(label=label, value=mode, variable=app.theme_mode,
                                      command=app.on_theme_mode_changed, state=state)
        self.add_cascade(label="Darstellung", menu=view_menu, underline=0)

        window_menu = tk.Menu(self, tearoff=False)
        window_menu.add_command(label="Normal", command=self.normal)
        window_menu.add_command(label="Vollbild", command=self.maximize)
        window_menu.add_command(label="Minimiert", command=lambda: self.app.iconify())
        self.add_cascade(label="Fenster", menu=window_menu, underline=0)

    def maximize(self):
        try:
            self.app.state("zoomed")  # Windows, macOS
        except tk.TclError:
            self.app.attributes("-zoomed", True)  # Linux (X11)

    def normal(self):
        try:
            self.app.state("normal")
            self.app.attributes("-zoomed", False)
        except tk.TclError:
            pass


class GroupLayout(ttk.Frame):
    MAX_LINES_PER_TICK = 200

    def __init__(self, master):
        super().__init__(master)

        self.preferences = Preferences(self)
        self.preferences.grid(row=0, column=0, columnspan=2, padx=10, pady=(10, 5), sticky=tk.EW)

        self.input_directory = FrameInputDirectory(self)
        self.input_directory.grid(row=1, column=0, columnspan=2, padx=10, pady=5, sticky=tk.EW)

        self.output_directory = FrameOutputDirectory(self)
        self.output_directory.grid(row=2, column=0, columnspan=2, padx=10, pady=5, sticky=tk.EW)

        self.subprocess_output = SubprocessOutput(self)
        self.subprocess_output.grid(row=3, column=0, columnspan=2, padx=10, pady=5, sticky=tk.NSEW)

        self.start_button = ttk.Button(self, text="Beck-View-Movie starten",
                                       style="beck-view-movie-gui.TButton",
                                       command=self.start_movie)
        self.start_button.grid(row=4, column=0, padx=10, pady=(5, 10), sticky=tk.EW)

        self.stop_button = ttk.Button(self, text="Beck-View-Movie stoppen",
                                      style="beck-view-movie-gui.TButton",
                                      command=self.stop_movie,
                                      state="disabled")
        self.stop_button.grid(row=4, column=1, padx=10, pady=(5, 10), sticky=tk.EW)

        self.grid_rowconfigure(3, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self.process: subprocess.Popen | None = None
        self.output_queue: queue.Queue = queue.Queue()

    # ------------------------------------------------------------------ helpers
    def log(self, text: str):
        self.subprocess_output.append(text)

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _set_running_state(self, running: bool):
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def refresh_theme_colors(self):
        """Wird von Application nach jedem Theme-Wechsel aufgerufen."""
        self.subprocess_output.refresh_colors()

    def build_command(self) -> list[str]:
        prefs = self.preferences
        timestamp = datetime.now().strftime("%Y-%m-%d-%H-%M")
        quality = prefs.quality.get()
        fps = prefs.fps_var.get()
        name = f"{self.output_directory.get_filename()}_{quality}_{fps}fps_{timestamp}"

        film_resolution = prefs.film_resolution.get()
        if film_resolution != "automatic":
            film_resolution = film_resolution.replace(" ", "")

        command = [
            str(BECK_VIEW_MOVIE_PATH),
            f"--input-path={self.input_directory.get()}",
            f"--output-path={self.output_directory.get_path()}",
            f"--name={name}",
            f"--output-format={prefs.film_wrapper.get()}",
            f"--quality={quality}",
            f"--width-height={film_resolution}",
            f"--frames-per-second={fps}",
        ]
        if prefs.flip_vertical.get():
            command.append("--flip-vertical")
        if prefs.flip_horizontal.get():
            command.append("--flip-horizontal")

        tonemap_preset = prefs.film_tonemap.get()
        if tonemap_preset != Preferences.TONEMAP_NONE:
            command.append(f"--tone-mapper-preset={tonemap_preset}")
            command.append("--bracketing")

        command.append("--gui")
        return command

    # ------------------------------------------------------------------ start
    def start_movie(self):
        if self.is_running():
            self.log("Beck-View-Movie-GUI - Beck-View-Movie läuft bereits!\n")
            return

        self.log("Beck-View-Movie-GUI - Starte Filmgenerierung...\n")

        if not BECK_VIEW_MOVIE_PATH.exists():
            self.log(f"Beck-View-Movie-GUI - Programm nicht gefunden: {BECK_VIEW_MOVIE_PATH}\n")
            return
        if not Path(self.input_directory.get()).is_dir():
            self.log(f"Beck-View-Movie-GUI - Eingabeverzeichnis existiert nicht: "
                     f"{self.input_directory.get()}\n")
            return
        if not any(Path(self.input_directory.get()).glob(FRAME_PATTERN)):
            self.log(f"Beck-View-Movie-GUI - Im Eingabeverzeichnis wurden keine Bilder "
                     f"('{FRAME_PATTERN}') gefunden: {self.input_directory.get()}\n")
            return

        command = self.build_command()
        self.log(f"Beck-View-Movie-GUI - Beck-View-Movie wird mit folgenden Parametern gestartet: {' '.join(command)}\n")

        popen_kwargs: dict = dict(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # stderr in denselben Strom, sonst Pipe-Stau
            # Binärmodus: dekodiert wird im Reader-Thread, damit \r (tqdm) erhalten bleibt
        )
        if IS_WINDOWS:
            popen_kwargs["creationflags"] = (subprocess.HIGH_PRIORITY_CLASS
                                             | subprocess.CREATE_NEW_PROCESS_GROUP
                                             | subprocess.CREATE_NO_WINDOW)
        else:
            popen_kwargs["start_new_session"] = True

        try:
            self.process = subprocess.Popen(command, **popen_kwargs)
        except OSError as e:
            self.log(f"Beck-View-Movie-GUI - Fehler beim Starten des Subprozesses: {e}\n")
            self.process = None
            return

        self.output_queue = queue.Queue()
        threading.Thread(target=self._reader_thread,
                         args=(self.process, self.output_queue),
                         daemon=True).start()

        self._set_running_state(True)
        self.after(50, self._poll_output)

    @staticmethod
    def _reader_thread(process: subprocess.Popen, out_queue: queue.Queue):
        """Läuft im Hintergrund: liest zeilenweise und meldet am Ende den Return-Code."""
        try:
            assert process.stdout is not None
            # newline="" verhindert, dass \r in \n umgewandelt wird (Standard im Textmodus).
            # Zeilen enden hier weiterhin an \r, \n oder \r\n, werden aber unverändert geliefert.
            reader = io.TextIOWrapper(process.stdout, encoding="utf-8",
                                      errors="replace", newline="")
            for line in reader:
                out_queue.put(("line", line))
        finally:
            out_queue.put(("done", process.wait()))

    def _poll_output(self):
        """Läuft im GUI-Thread: leert die Queue und aktualisiert das Textfeld."""
        finished = False
        for _ in range(self.MAX_LINES_PER_TICK):
            try:
                kind, payload = self.output_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self.log(payload)
            else:
                self.log(f"Beck-View-Movie-GUI - Beck-View-Movie wurde mit Return-Code "
                         f"'{payload}' beendet.\n")
                finished = True
                break

        if finished:
            self.process = None
            self._set_running_state(False)
        else:
            self.after(50, self._poll_output)

    # ------------------------------------------------------------------- stop
    def stop_movie(self):
        if not self.is_running():
            self.log("Beck-View-Movie-GUI - Kein laufender Prozess 'Beck-View-Movie' gefunden!\n")
            return

        self.log("Beck-View-Movie-GUI - Stoppe Beck-View-Movie ...\n")
        self.terminate_process()

    def terminate_process(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            if IS_WINDOWS:
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.terminate()
        except OSError as e:
            self.log(f"Beck-View-Movie-GUI - Fehler beim Stoppen von Beck-View-Movie: {e}\n")
            return
        # Reagiert der Prozess nicht, nach 5 s hart beenden
        self.after(5000, self._force_kill, process)

    def _force_kill(self, process: subprocess.Popen):
        if process.poll() is None:
            self.log("Beck-View-Movie-GUI - Prozess reagiert nicht, wird beendet (kill).\n")
            try:
                process.kill()
            except OSError:
                pass


class Application(BaseWindow):
    def __init__(self):
        self.settings = load_settings()
        mode = self.settings.get("theme_mode", "auto")
        if mode not in THEME_MODES:
            mode = "auto"
        initial_theme = resolve_theme_name(mode)

        if ThemedTk is not None:
            # themebg=True: Fensterhintergrund passt zum gewählten Theme (wichtig bei dunklen Themes)
            super().__init__(theme=initial_theme, themebg=True)
        else:
            print("ttkthemes nicht installiert - verwende Standard-Theme "
                  "(Umschalten hell/dunkel nicht möglich).", file=sys.stderr)
            super().__init__()

        self.theme_mode = tk.StringVar(value=mode)
        self._applied_theme = initial_theme if ThemedTk is not None else None

        self.title("Beck View Movie GUI")
        self.minsize(width=1400, height=840)
        self.geometry("1400x840")
        self.option_add("*tearOff", False)
        # größere Schrift in der Auswahlliste der Comboboxen
        self.option_add("*TCombobox*Listbox.font", BECK_VIEW_FONT)

        self._setup_styles()  # eigene Styles erst nach dem Theme setzen
        self._setup_icon()

        self.menu = MainMenu(self)
        self.config(menu=self.menu)

        self.layout = GroupLayout(self)
        self.layout.pack(fill="both", expand=True)
        self._restyle_comboboxes()

        self.protocol("WM_DELETE_WINDOW", self.on_closing)

        # Im Modus "Automatisch" regelmäßig das System abfragen
        self.after(THEME_POLL_MS, self._poll_system_theme)

    # ---------------------------------------------------------------- theming
    def on_theme_mode_changed(self):
        mode = self.theme_mode.get()
        self.settings["theme_mode"] = mode
        save_settings(self.settings)
        self._apply_theme(resolve_theme_name(mode))

    def _poll_system_theme(self):
        if self.theme_mode.get() == "auto":
            self._apply_theme(resolve_theme_name("auto"))
        self.after(THEME_POLL_MS, self._poll_system_theme)

    def _apply_theme(self, name: str):
        if ThemedTk is None or name == self._applied_theme:
            return
        try:
            self.set_theme(name)
        except tk.TclError as e:
            print(f"Theme '{name}' konnte nicht gesetzt werden: {e}", file=sys.stderr)
            return
        self._applied_theme = name
        self._setup_styles()  # Styles gelten pro Theme -> nach dem Wechsel neu setzen
        self.layout.refresh_theme_colors()
        self._restyle_comboboxes()

    def _restyle_comboboxes(self):
        """Die Aufklapplisten der Comboboxen sind klassische tk-Listboxen und folgen dem
        ttk-Theme nicht von selbst."""
        colors = themed_text_colors()
        for combo in self.layout.preferences.comboboxes():
            try:
                popdown = str(self.tk.call("ttk::combobox::PopdownWindow", combo))
                self.tk.call(f"{popdown}.f.l", "configure",
                             "-background", colors["background"],
                             "-foreground", colors["foreground"])
            except tk.TclError:
                pass

    @staticmethod
    def _setup_styles():
        style = ttk.Style()
        style.configure("beck-view-movie-gui.TButton", font=BECK_VIEW_FONT)
        style.configure("beck-view-movie-gui.TCheckbutton", font=BECK_VIEW_FONT)

    def _setup_icon(self):
        try:
            if sys.platform.startswith("win"):
                icon_file = find_asset("beck-view-movie-gui.ico")
                if icon_file:
                    self.iconbitmap(str(icon_file))
            else:
                icon_file = find_asset("beck-view-movie-logo.png")
                if icon_file:
                    self._icon = tk.PhotoImage(file=str(icon_file))
                    self.iconphoto(True, self._icon)
        except tk.TclError:
            pass  # Icon fehlt oder wird nicht unterstützt - nicht kritisch

    def on_closing(self):
        if self.layout.is_running():
            if not messagebox.askokcancel(
                    "Beenden",
                    "Beck-View-Movie läuft noch.\nProzess stoppen und Programm beenden?",
                    parent=self):
                return
            self.layout.terminate_process()
        self.destroy()


if __name__ == "__main__":
    Application().mainloop()