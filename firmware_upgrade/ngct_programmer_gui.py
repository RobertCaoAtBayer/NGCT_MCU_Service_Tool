import re
import os
import queue
import sys
from io import StringIO
import threading
import time
from datetime import datetime
from threading import Thread
from tkinter import Menu
import tkinter as tk
from tkinter import ttk
from tkinter import filedialog, messagebox
from collections import deque
from pathlib import Path
# noinspection PyPackageRequirements
from ftd2xx import DeviceError
import json

from ngct_ftdi_programmer import do_mcu_or_fcm_mot_upgrade
from ngct_ftdi_programmer import MCUProgrammer, open_ftdi_device

HELP_COMMAND = "HELP\r\n"
HELP_RES_PATTERN = r'^[A-Z].*'
LOG_DIR = os.path.join(str(Path.home()), "actargo_programmer_gui_logs")

# Compact defaults so the tool fits low-resolution laptops (e.g. 800x600).
DEFAULT_GEOMETRY = "780x480"
MIN_WINDOW_SIZE = (640, 450)
DEFAULT_FONT_SIZE = 10
UI_BUTTON_PADDING = (4, 2)
UI_TAB_PADDING = [6, 2]
PROGRESS_BAR_THICKNESS = 16
COMMAND_BUTTONS_PER_ROW = 5


class StdoutRedirector:
    def __init__(self, programmer_gui, is_stdio:bool):
        self.actargo_programmer_gui = programmer_gui # Reference to the ActargoProgrammerGUI instance
        self.is_stdio = is_stdio
        if is_stdio:
            self.old_stdout = sys.stdout
            sys.stdout = self
        else:
            self.old_stdout = sys.stderr
            sys.stderr = self
        self.buffer = StringIO()


    def write(self, text):
        self.old_stdout.write(text)  # Still write to original stdout
        self.buffer.write(text)
        if text.endswith('\n'):  # Flush on newline or long text
            self.flush()

    def flush(self):
        text = self.buffer.getvalue()
        if text:
            self.actargo_programmer_gui.update_stdout(text, self.is_stdio)
            self.buffer = StringIO()

    def close(self):
        self.buffer.close()
        if self.is_stdio:
            sys.stdout = self.old_stdout
        else:
            sys.stderr = self.old_stdout




class ActargoProgrammerGUI:
    def __init__(self, enable_command_list=False):
        self.commands = {
            "MCU": {},
            "FCM": {}
        }

        self._enable_command_list = enable_command_list
        self.upgrade_stdio_content = None
        self.enable_stdio_redirection = False
        # Progress and log lines from the upgrade worker. Drained on the Tk thread.
        self._ui_queue: queue.Queue = queue.Queue()
        # Add stdout redirection
        self.stdout_redirector = StdoutRedirector(self, is_stdio=True)
        self.stderr_redirector = StdoutRedirector(self, is_stdio=False)

        self.is_mcu = True
        self._ftdi_file_handle = None   # the device will be opened when change to mcu or fcm tab
        self._upgrade_in_progress = False
        self._read_full_response = False
        if not os.path.exists(LOG_DIR):
            os.makedirs(LOG_DIR)
        self.log_filename = os.path.join(LOG_DIR, datetime.now().strftime("%Y%m%d_%H%M%S") + ".txt")
        self.recent_json_filename = os.path.join(LOG_DIR, "recent_files.json")
        self.command_list_filename = os.path.join(LOG_DIR, "command_list.json")
        self.log_file = open(self.log_filename, 'w')
        print("Created log file:", self.log_filename)

        self.root = tk.Tk()
        self.root.title("Actargo MCU Firmware Upgrade Tool V3.0")
        self.root.minsize(*MIN_WINDOW_SIZE)
        self.root.geometry(DEFAULT_GEOMETRY)

        # Create a menu bar
        self.menu_bar = Menu(self.root)
        self.root.config(menu=self.menu_bar)

        # firmware upgrade variables
        self.file_path = tk.StringVar()  # Create a StringVar to store the file path
        self.filename_var = tk.StringVar()  # Create a StringVar to store the file path
        self.progress_var = tk.IntVar()
        self.upgrade_button = None
        self._rx_text_queue = deque(maxlen=1000)

        # -----------------------------------------------------------
        file_menu = Menu(self.menu_bar, tearoff=0)
        self.menu_bar.add_cascade(label="Options", menu=file_menu)
        self.options_menu = file_menu
        self.show_bottom_panel = tk.BooleanVar(value=True)
        file_menu.add_checkbutton(
            label="Show Bottom Panel",
            variable=self.show_bottom_panel,
            command=self._toggle_bottom_panel,
        )
        file_menu.add_separator()
        file_menu.add_command(label="Reset MCU", command=self._on_reset_mcu)
        self._reset_menu_index = file_menu.index("end")
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.on_quit)
        self._exit_menu_index = file_menu.index("end")

        self.history_commands = []
        self.recent_files = []
        self.curr_command = 0
        self.font_size = DEFAULT_FONT_SIZE
        self.param_hint = tk.StringVar(self.root)
        self.param_hint.set("")

        self.load_recent_files()  # Load recent files from the file

        self.style = ttk.Style()
        self.style.configure("TNotebook.Tab", font=("System", DEFAULT_FONT_SIZE), padding=UI_TAB_PADDING)
        self.style.configure(
            "Yellow.TButton",
            # background="red",
            font=("Helvetica", DEFAULT_FONT_SIZE),
            padding=UI_BUTTON_PADDING,
        )
        self.style.configure(
            "Red.TButton", 
            background="red",
            foreground="black",
            font=("Helvetica", DEFAULT_FONT_SIZE), 
            padding=UI_BUTTON_PADDING)

        self.notebook = notebook = ttk.Notebook(self.root, padding=0)
        notebook.grid(row=1, column=0, sticky="nsew")

        self.upgrade_tab = ttk.Frame(notebook)
        self.mcu_tab = ttk.Frame(notebook)

        notebook.add(self.upgrade_tab, text="Upgrade")
        notebook.add(self.mcu_tab, text="MCU")

        self.button_panel = ttk.Frame(self.mcu_tab)
        self.button_panel.grid(row=3, column=0, sticky="ew", padx=1, pady=1)
        self.button_panel.grid_columnconfigure(0, weight=1)
        self.button_panel.grid_columnconfigure(2, weight=1)

        ttk.Frame(self.button_panel).grid(row=0, column=0, sticky="ew")
        self.button_center = ttk.Frame(self.button_panel)
        self.button_center.grid(row=0, column=1)
        ttk.Frame(self.button_panel).grid(row=0, column=2, sticky="ew")

        command_list = [ ("STOP", "STOP"),
                         ("DISENGAGE", "DISENGAGE ALL"),
                         ("FIND PLUNGER", "FIND_PLUNGER ALL"),
                         ("PURGE", "PURGE ALL"),
                         ("FILL", "FILL ALL -1 20 0"),
                         ("AUTO PRIME", "AUTO_PRIME 5 120 2000 0 0 0 5 5 10 20 0 0 100 40 20 40 0 500 1"),
                         ("PRIME F5", "PRIME FLUSH 50 20"),
                         ("PRIME C5", "PRIME CONTRAST 50 20"),
                         ("DIGEST", "DIGEST 100"),
                         ("INJECT DIGEST", "INJECT_DIGEST 100")
                         ]
        temp_list = None
        if os.path.exists(self.command_list_filename):
            with open(self.command_list_filename, "r") as fh:
                try:
                    temp_list = json.load(fh)
                except Exception as ex:
                    print("Failed to load", self.command_list_filename)
                    print("Error:", ex)
                    temp_list = None
        if temp_list is None:
            with open(self.command_list_filename, "w") as fh:
                json.dump(command_list, fh, indent=4)
        else:
            command_list = temp_list

        self._layout_command_buttons(command_list)

        self.keyboard_panel = ttk.Frame(self.mcu_tab)
        self.keyboard_panel.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
        self.keyboard_panel.grid_columnconfigure(0, weight=1)

        self.text_input = ttk.Entry(self.keyboard_panel, font=("Arial", DEFAULT_FONT_SIZE), foreground="grey")
        self.text_input.insert(0, "Enter Command Here...")
        self.text_input.bind("<FocusIn>", lambda e: self.on_entry_click("Enter Command Here..."))
        self.text_input.grid(row=0, column=0, padx=2, pady=2, sticky="ew")
        self.text_input.bind('<Return>', self.enter_command)
        self.text_input.bind('<Up>', lambda e: self.toggle_history_command(e, True))
        self.text_input.bind('<Down>', lambda e: self.toggle_history_command(e, False))


        # add a dropdown menu for the command history
        self.command_history_var = tk.StringVar(self.root)
        self.command_history_var.set("Command History")
        self.command_history_menu = ttk.OptionMenu(
            self.keyboard_panel,
            self.command_history_var,
            "Command History",
            *self.history_commands,
            command=self.on_command_history_selected
        )
        self.command_history_menu.grid(row=0, column=1, padx=2, pady=2)

        self.param_hint_label = tk.Label(self.keyboard_panel, font=("Arial", DEFAULT_FONT_SIZE), textvariable=self.param_hint,
                                         anchor="w")
        self.param_hint_label.grid(row=1, column=0, columnspan=2, padx=2, pady=0, sticky="ew")


        self.mcu_tab.grid_rowconfigure(1, weight=1)
        self.mcu_tab.grid_columnconfigure(0, weight=1)

        self.mcu_left_frame = ttk.Frame(self.mcu_tab, borderwidth=0)
        self.mcu_left_frame.grid(row=1, column=0, sticky="nsew")
        self.mcu_left_frame.grid_rowconfigure(1, weight=1)
        self.mcu_left_frame.grid_columnconfigure(1, weight=1)

        if self._enable_command_list:
            self.mcu_tab.grid_columnconfigure(1, weight=0, minsize=120)
            self.mcu_right_frame = ttk.Frame(self.mcu_tab, borderwidth=0, width=0)
            self.mcu_right_frame.grid(row=1, column=1, sticky="nsew", padx=4)
            self.mcu_right_frame.grid_rowconfigure(0, weight=1)
            self.mcu_right_frame.grid_columnconfigure(1, weight=0)
            self.mcu_scrollable = self.add_scrollable_section(self.mcu_right_frame)

        self.mcu_main_content = tk.Text(
            self.mcu_tab,
            font=("Arial", DEFAULT_FONT_SIZE),
            borderwidth=0,
            wrap="word",
            background="#1E1F22",
            foreground="white",
        )
        self.mcu_main_content.grid(row=1, column=0, sticky="nsew")
        self.mcu_main_content.configure(state="disabled")
        # Bind the Ctrl+C shortcut to the copy_selected_text method in the __init__ method of DebugGUI
        self.mcu_main_content.bind('<Control-c>', self._on_copy_mcu_selected_text)

        self._create_upgrade_tab_contents()

        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(0, weight=1)

        notebook.bind_all("<<NotebookTabChanged>>", self._on_tab_change)

        self._read_thread = None
        self._stop_read_thread = False
        # the reading thread will be start when change to fcm or fcm tab
        # self.start_read_thread()

        # start the update GUI loop
        # noinspection PyTypeChecker
        self.root.after(2000, self._on_update_rx_queue)
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit)

        # Bind the Ctrl+Num+ shortcut to the increase_font_size
        self.root.bind('<Control-minus>', self.decrease_font_size)
        self.root.bind('<Control-plus>', self.increase_font_size)
        self.root.bind('<Control-x>', self._clear_screen)

        # loading command
        for target in ["MCU", "FCM"]:
            filename = os.path.join(LOG_DIR, f"{target}_commands.json")
            if os.path.exists(filename):
                with open(filename, 'r') as fh:
                    self.commands[target] = json.load(fh)
                    print("Loaded", filename)

    def _layout_command_buttons(self, command_list: list) -> None:
        """Place MCU shortcut buttons centered; side panels absorb horizontal stretch."""
        for index, (text, cmd) in enumerate(command_list):
            row = index // COMMAND_BUTTONS_PER_ROW
            column = index % COMMAND_BUTTONS_PER_ROW
            # make the "STOP" button red
            if text == "STOP":
                style = "Red.TButton"
            else:
                style = "Yellow.TButton"
            button = ttk.Button(
                self.button_center,
                text=text,
                style=style,
                command=lambda c=cmd: self.send_command(c),
            )
            button.grid(row=row, column=column, padx=1, pady=1)

    def _toggle_bottom_panel(self) -> None:
        """Show or hide the MCU shortcut button panel from the Options menu."""
        if self.show_bottom_panel.get():
            self.button_panel.grid(row=3, column=0, sticky="ew", padx=1, pady=1)
        else:
            self.button_panel.grid_remove()

    def on_command_history_selected(self, value):
        if value and value != "Command History":
            self.text_input.delete(0, "end")
            self.text_input.insert(0, value)
            self.text_input.icursor(tk.END)  # Move cursor to end
            self.text_input.focus()

            self.command_history_var.set(value)

    # Update the menu after each command entry:
    def update_command_history_menu(self):
        menu = self.command_history_menu["menu"]
        menu.delete(0, "end")
        for cmd in reversed(self.history_commands):
            menu.add_command(label=cmd, command=lambda c=cmd: self.on_command_history_selected(c))


    # noinspection PyUnusedLocal
    def decrease_font_size(self, event=None):
        current_size = self.font_size
        new_size = max(current_size - 1, 5)
        self.font_size = new_size
        self.change_font_size(new_size)

    # noinspection PyUnusedLocal
    def increase_font_size(self, event=None):
        current_size = self.font_size
        new_size = min(current_size + 1, 20)
        self.font_size = new_size
        self.change_font_size(new_size)

    def change_font_size(self, font_size):
        font = ("Arial", font_size)
        self.mcu_main_content.configure(font=font)
        self.upgrade_stdio_content.configure(font=font)

    # Add this method to the DebugGUI class
    # noinspection PyUnusedLocal
    def _on_copy_mcu_selected_text(self, event=None):
        try:
            selected_text = self.mcu_main_content.selection_get()
            # Preserve line breaks, but strip leading/trailing whitespace from each line
            arr = [line.strip() for line in selected_text.splitlines()]
            for line in arr:
                print("cx", line.split("\n"))

            output_text = "\n".join(arr)
            self.root.clipboard_clear()
            self.root.clipboard_append(output_text)
            self.root.update()  # Necessary to make changes permanent
        except tk.TclError:
            pass  # No text selected

    # noinspection PyUnusedLocal
    def _on_copy_stdio_selected_text(self, event=None):
        try:
            selected_text = self.upgrade_stdio_content.selection_get()
            selected_text = "\n".join([line.strip() for line in selected_text.splitlines()])
            self.root.clipboard_clear()
            self.root.clipboard_append(selected_text)
        except tk.TclError:
            pass

    def on_quit(self):
        if self._upgrade_in_progress:
            return
        self.save_recent_files()
        self.stop_read_thread()
        # Restore original stdout
        self.stdout_redirector.close()
        self.stderr_redirector.close()
        self.root.quit()


    def get_ftdi_handle(self):
        if self._ftdi_file_handle is None:
            try:
                self._ftdi_file_handle = open_ftdi_device()
            except Exception as err:
                print("ERROR: Fail to open the FTDI device:", err)
                return None
        return self._ftdi_file_handle

    def close_ftdi_handle(self):
        if self._ftdi_file_handle is not None:
            try:
                self._ftdi_file_handle.close()
            except Exception as err:
                print("ERROR: Fail to close the FTDI device:", err)
            self._ftdi_file_handle = None

    def _on_reset_mcu(self):
        if self._upgrade_in_progress:
            return
        MCUProgrammer.set_serial_debug(self.get_ftdi_handle(), True, True)
        MCUProgrammer.set_serial_debug(self.get_ftdi_handle(), is_mcu=self.is_mcu, force_reset=False)

    def _create_upgrade_tab_contents(self):
        # Create the upgrade tab content
        root = self.upgrade_tab
        # --------------------------
        self.button_frame = button_frame = tk.Frame(root)
        button_frame.pack(fill='x', expand=False)
        button_frame.grid_columnconfigure(1, weight=1)

        self.file_select_button = ttk.Button(button_frame, text="Select MOT",  style="Yellow.TButton", command=self.open_file_dialog)
        self.file_select_button.grid(row=0, column=0, padx=2, pady=2)

        # Add a dropdown menu for recent files
        self.recent_files_menu = ttk.OptionMenu(button_frame, self.filename_var, "select from recently used filename",*self.recent_files,
                                                style="Yellow.TButton",
                                                direction="below",
                                               command=lambda x: self.on_recent_file_selected(self.filename_var.get()))
        self.recent_files_menu.grid(row=0, column=1, padx=2, pady=2, sticky="ew")  # Center the button and allow it to expand

        self.upgrade_button = ttk.Button(button_frame, text="Upgrade", style="Yellow.TButton", command=self._on_firmware_upgrade)
        self.upgrade_button.grid(row=0, column=2, padx=2, pady=2)  # Center the button and allow it to expand


        # ----------------------------------------
        progress_frame = tk.Frame(root)
        progress_frame.pack(fill='x', expand=False)
        progress_frame.columnconfigure(1, weight=1)


        # Label for the progress bar
        fw_label = tk.Label(progress_frame, text="Mot file:",  justify='right', anchor='e', font=("Arial", DEFAULT_FONT_SIZE))
        fw_label.grid(row=0, column=0, sticky='ew', padx=2)
        # Add a label to show the selected file name (wrap so long paths fit 800x600)
        self.selected_file_label = tk.Label(
            progress_frame,
            text="",
            justify='left',
            font=("Arial", DEFAULT_FONT_SIZE),
            anchor='w',
            wraplength=520,
        )
        self.selected_file_label.grid(row=0, column=1, sticky='ew', padx=2)
        progress_frame.bind(
            "<Configure>",
            lambda e: self.selected_file_label.configure(wraplength=max(200, e.width - 100)),
        )


        # Label for the progress bar
        progress_label = tk.Label(progress_frame, text="Upgrade Progress:", justify='right', anchor='e', font=("Arial", DEFAULT_FONT_SIZE))
        progress_label.grid(row=1, column=0, sticky='w', padx=2)

        # Compact progress bar for low-resolution screens
        self.style.configure('Taller.Horizontal.TProgressbar', troughcolor='blue', thickness=PROGRESS_BAR_THICKNESS)

        # Progress bar
        progress_bar = ttk.Progressbar(progress_frame, orient="horizontal", length=100, mode="determinate",
                                       variable=self.progress_var, style='Taller.Horizontal.TProgressbar')
        progress_bar.grid(row=1, column=1, sticky='ew', padx=2)
        progress_frame.columnconfigure(1, weight=1)  # Make the progress bar expandable

        stdio_frame = tk.Frame(root)
        stdio_frame.pack(fill='both', expand=True, pady=2, padx=2)

        self.upgrade_stdio_content = tk.Text(
            stdio_frame,
            font=("Arial", DEFAULT_FONT_SIZE),
            borderwidth=0,
            wrap="word",
            background="#1E1F22",
            foreground="white",
        )
        self.upgrade_stdio_content.tag_configure("red_text", foreground="red")
        self.upgrade_stdio_content.tag_configure("blue_text", foreground="blue")

        self.upgrade_stdio_content.grid(row=0, column=0, sticky="nsew")
        self.upgrade_stdio_content.configure(state="disabled")
        self.upgrade_stdio_content.bind('<Control-c>', self._on_copy_stdio_selected_text)
        stdio_frame.columnconfigure(0, weight=1)
        stdio_frame.rowconfigure(0, weight=1)

    def open_file_dialog(self):
        filename = filedialog.askopenfilename(filetypes=[("MOT files", "*.mot")])
        if filename:
            self.on_recent_file_selected(filename)

    def update_recent_files(self, filename):
        if len(filename) == 0:
            return
        if filename in self.recent_files:
            self.recent_files.remove(filename)
        self.recent_files.insert(0, filename)
        if len(self.recent_files) > 10:  # Limit the number of recent files to 10
            self.recent_files.pop()
        self.update_recent_files_menu()
        self.save_recent_files()

    def update_recent_files_menu(self):
        menu = self.recent_files_menu["menu"]
        menu.delete(0, "end")
        for file in self.recent_files:
            menu.add_command(label=file, command=lambda f=file: self.on_recent_file_selected(f))

    def on_recent_file_selected(self, filename):
        self.file_path.set(filename)
        self.selected_file_label.config(text=f"{filename}")  # Update the label
        print(f"Selected: {filename}")
        self.update_recent_files(filename)

    def save_recent_files(self):
        with open(self.recent_json_filename, 'w') as file:
            info = {"recent_files": self.recent_files, "history_commands": self.history_commands}
            json.dump(info, file)

    def load_recent_files(self):
        self.recent_files = []
        if os.path.exists(self.recent_json_filename):
            with open(self.recent_json_filename, 'r') as file:
                json_str = file.read()
                if len(json_str) > 0:
                    info = json.loads(json_str)
                    print(f"Loaded {len(info)} recent mot files", info)
                    if isinstance(info, dict):
                        self.history_commands = info.get("history_commands", [])
                        self.recent_files = info.get("recent_files", [])
                    elif isinstance(info, list):
                        # backward compatibility - expect a list of recent files
                        self.recent_files = info

    def disable_ui_for_upgrade(self, is_disable):
        if is_disable:
            # self.button_frame.pack_forget()
            self.file_select_button.config(state="disabled")
            self.upgrade_button.config(state="disabled")
            self.recent_files_menu.config(state="disabled")

            # disable notebook from switching tabs
            for i, tab in enumerate(self.notebook.tabs()):
                if self.notebook.tab(tab, "text") != "Upgrade":
                    self.notebook.tab(tab, state='disabled')
        else:
            # show the upgrade button again
            # self.button_frame.pack()
            self.file_select_button.config(state="normal")
            self.upgrade_button.config(state="normal")
            self.recent_files_menu.config(state="normal")
            for i, tab in enumerate(self.notebook.tabs()):
                if self.notebook.tab(tab, "text") != "Upgrade":
                    self.notebook.tab(tab, state='normal')
        self.progress_var.set(0)
        self.root.update_idletasks()

    # noinspection DuplicatedCode
    def _on_firmware_upgrade(self):
        mot_filename = self.file_path.get()
        if not os.path.exists(mot_filename):
            print("ERROR: need to specify a mot file")
            return

        # popup a message box to confirm the firmware upgrade and to prevent accidental multiple clicks
        if messagebox.askokcancel("Confirming Firmware Upgrading", "Do you want to load %s" % (os.path.basename(mot_filename))):
            self.filename_var.set(os.path.basename(mot_filename))
            self.disable_ui_for_upgrade(True)

            # noinspection PyTypeChecker
            self.root.after(50, self._do_upgrade)

    def _queue_upgrade_progress(self, current_value: int, max_value: int) -> None:
        """Queue a progress percent from the upgrade worker. Tk is updated on the main thread."""
        if max_value > 0:
            current_value = int(current_value / max_value * 100)
        self._ui_queue.put(("progress", current_value))

    def _do_upgrade(self):
        mot_filename = self.file_path.get()
        print("Firmware upgrade confirmed", mot_filename)
        ftdi_device = self.get_ftdi_handle()
        if ftdi_device is None:
            print("ERROR: FTDI device is not opened")
            # show the upgrade button again
            self.disable_ui_for_upgrade(False)

            return
        # The FTDI device will be closed in the do_mcu_or_fcm_mot_upgrade function.
        # The MCU read thread is already stopped on the Upgrade tab, so the worker owns the handle.
        self._ftdi_file_handle = None
        self._upgrade_in_progress = True
        self._set_upgrade_menu_enabled(False)
        upgrade_thread = Thread(
            target=self._upgrade_worker,
            args=(mot_filename, ftdi_device),
            name="firmware-upgrade",
        )
        upgrade_thread.start()

    def _upgrade_worker(self, mot_filename: str, ftdi_device) -> None:
        try:
            do_mcu_or_fcm_mot_upgrade(
                mot_filename,
                ftdi_file_handle=ftdi_device,
                device_description=None,
                verify=False,
                update_function=self._queue_upgrade_progress,
                dump_extract_filename=None
            )
        except Exception as err:
            print("ERROR: firmware upgrade failed:", err)
        self._ui_queue.put(("upgrade_done", None))

    def _on_upgrade_finished(self) -> None:
        try:
            self._ftdi_file_handle = open_ftdi_device()
        except Exception as err:
            print("ERROR: Fail to open the FTDI device:", err)
            self._ftdi_file_handle = None
        self._upgrade_in_progress = False
        self._set_upgrade_menu_enabled(True)
        self.disable_ui_for_upgrade(False)
        # switch self.notebook to "MCU" tab after upgrade
        self.notebook.select(self.mcu_tab)

    def _set_upgrade_menu_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.options_menu.entryconfigure(self._reset_menu_index, state=state)
        self.options_menu.entryconfigure(self._exit_menu_index, state=state)

    def _drain_ui_queue(self) -> None:
        """Apply upgrade progress, log text, and completion on the Tk thread."""
        latest_progress = None
        finished = False
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                latest_progress = payload
            elif kind == "stdout":
                text, is_stdio = payload
                self._apply_stdout(text, is_stdio)
            elif kind == "upgrade_done":
                finished = True
        if latest_progress is not None:
            self.progress_var.set(latest_progress)
        if finished:
            self._on_upgrade_finished()

    # noinspection PyUnusedLocal
    def _clear_screen(self, event=None):
        print("clear screen", self.is_mcu)
        widget = self.mcu_main_content
        widget.configure(state="normal")  # Enable editing if the widget is disabled
        widget.delete("1.0", tk.END)  # Clear all text from the widget
        widget.configure(state="disabled")  # Re-disable the widget if necessary

    # noinspection PyUnusedLocal
    def toggle_history_command(self, event, up):
        if up:
            self.text_input.delete(0, "end")
            self.text_input.insert(0, self.history_commands[self.curr_command - 1])
            self.curr_command = max(1, self.curr_command - 1)
        else:
            if self.curr_command == len(self.history_commands):
                self.text_input.delete(0, "end")
                self.text_input.insert(0, "")
            else:
                self.text_input.delete(0, "end")
                self.text_input.insert(0, self.history_commands[self.curr_command])
                self.curr_command = min(len(self.history_commands), self.curr_command + 1)

    @staticmethod
    def add_scrollable_section(parent):

        scrollbar = tk.Scrollbar(parent, orient="vertical", borderwidth=0)
        scrollbar.grid(row=0, column=1, sticky="ns")
        canvas = tk.Canvas(parent, yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.config(command=canvas.yview)

        scrollable_content = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=scrollable_content, anchor="nw")
        scrollable_content.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        return scrollable_content

    def on_entry_click(self, text):
        self.text_input.config(foreground='black')
        if self.text_input.get() == text:
            self.text_input.delete(0, "end")
            self.text_input.insert(0, '')

    def run(self):
        self.root.mainloop()

    # noinspection PyUnusedLocal
    def _on_tab_change(self, event):
        active_tab = self.notebook.tab(self.notebook.select(), "text")
        print("Active tab:", active_tab)
        if active_tab == "Upgrade":
            self.stop_read_thread()
            self.enable_stdio_redirection = True
        else:
            self.enable_stdio_redirection = False
            if self._ftdi_file_handle is None:
                try:
                    self._ftdi_file_handle = open_ftdi_device()
                except Exception as err:
                    print("ERROR: Fail to open the FTDI device:", err)
                    return

            self.is_mcu = active_tab == "MCU"
            MCUProgrammer.set_serial_debug(self._ftdi_file_handle, self.is_mcu, False)
            self.start_read_thread()
            if self._enable_command_list:
                self.construct_command_list(active_tab, self.mcu_scrollable)

    def stop_read_thread(self):
        if self._read_thread is None:
            return
        print("Stopping read thread")
        self._stop_read_thread = True
        self.send_command("")  # send a command to unblock the read thread
        # wait for the thread to finish
        self._read_thread.join(1)
        print("Stopped read thread")
        if self._read_thread.is_alive():
            # not sure why the thread is not exiting without timeout joining()
            print('_read_thread is still running')
        else:
            print('_read_thread has terminated')
        self._read_thread = None

    def start_read_thread(self):
        if self._read_thread is not None:
            return  # already started
        print("start_read_thread")
        self._stop_read_thread = False
        self._read_thread = Thread(target=self._read_thread_function)
        self._read_thread.start()

    def _on_update_rx_queue(self):
        self._drain_ui_queue()
        if self._read_full_response:
            # if we are waiting for a full response, we need to wait for the read thread to finish
            # noinspection PyTypeChecker
            self.root.after(50, self._on_update_rx_queue)
            return

        full_response = ""
        while len(self._rx_text_queue):
            if self._read_full_response:
                break

            res = self._rx_text_queue.popleft()
            full_response += res
        if full_response != "":
            self.update_debug_serial(full_response)

        # noinspection PyTypeChecker
        self.root.after(50, self._on_update_rx_queue)

    def _read_thread_function(self):
        print("_read_thread is starting...")
        while True:
            if self._stop_read_thread:
                break
            time.sleep(0.02)
            if self._ftdi_file_handle is None:
                continue

            res = self._ftdi_file_handle.read(512)
            if len(res):
                try:
                    self._rx_text_queue.append(res.decode('utf-8'))
                except Exception as err:
                    print(f"Reading thread Error: {err}, res: {res.hex()}")
                    self.close_ftdi_handle()
                    time.sleep(0.5)
                    if self._stop_read_thread:
                        break
                    continue
        print("_read_thread is exiting")
        self.close_ftdi_handle()

    def update_stdout(self, full_response, is_stdio):
        """ output stdout to the text box """
        if threading.current_thread() is not threading.main_thread():
            self._ui_queue.put(("stdout", (full_response, is_stdio)))
            return
        self._apply_stdout(full_response, is_stdio)

    def _apply_stdout(self, full_response, is_stdio):
        if self.upgrade_stdio_content is None:
            return
        if full_response and len(full_response) > 0:
            full_response = full_response.replace("\r", "")
        widget = self.upgrade_stdio_content
        self.log_file.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')}] {full_response}")
        self.log_file.flush()

        if self.enable_stdio_redirection:
            widget.configure(state="normal")
            if is_stdio:
                widget.insert(tk.END, full_response)
            else:
                widget.insert(tk.END, full_response, 'red_text')
            widget.see(tk.END)
            widget.configure(state="disabled")
            self.root.update_idletasks() # Update the GUI to reflect the changes

    def update_debug_serial(self, full_response):
        """ Output serial debug to the text box """
        if full_response and len(full_response) > 0:
            full_response = full_response.replace("\r", "")
        widget = self.mcu_main_content
        self.log_file.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.f')[:-3]} cmd_response] {full_response}")

        widget.configure(state="normal")
        widget.insert(tk.END, full_response)
        widget.see(tk.END)
        widget.configure(state="disabled")


    def send_command(self, command: str, read_response=False) -> str | None:
        command = command.strip()
        if read_response:
            self._read_full_response = True
            time.sleep(0.1) # wait for the read thread to finish
            self._rx_text_queue.clear()
        self.log_file.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}] TX:  {command}\n")
        command += '\r'
        fh = self.get_ftdi_handle()
        if fh is None:
            print("send_command: FTDI device is not opened")
            return None
        try:
            fh.write(command.encode('utf-8'))
        except DeviceError as err:
            print("send_command FTDI device error:", err)
            self.close_ftdi_handle()
            return None

        if read_response:
            full_response = ""
            time.sleep(0.1)
            wait_count = 0
            while True:
                if len(self._rx_text_queue) == 0:
                    time.sleep(0.1)
                    wait_count += 1
                    if wait_count > 5:
                        print("timeout")
                        break
                    continue
                wait_count = 0
                res = self._rx_text_queue.popleft()
                full_response += res
                if "!OK" in res:
                    break

            time.sleep(0.2)
            self._rx_text_queue.clear()
            self._read_full_response = False
            return full_response
        return None

    def construct_command_list(self, target, scrollable_content):
        if len(scrollable_content.winfo_children()) > 0:
            return # already constructed

        if len(self.commands[target]) == 0:
            result = ""
            self.send_command("", read_response=False) # send a command to unblock the read thread
            time.sleep(0.1)
            for _ in range(1):
                result = self.send_command(HELP_COMMAND, read_response=True)
                if result is None:
                    continue
                if len(result) > 100:
                    break
                # else it is too short for help response, it probably has a bad response, so retry
                print("retrying")

            # Find the first help line line contain ":\r\n"
            first_line = result.find(":\r\n")
            if first_line == -1:
                print("Bad response", result)
                return   # bad response
            result = result[first_line + 3:]
            commands = re.findall(HELP_RES_PATTERN, result, re.MULTILINE)

            for item in commands:
                if '@' in item:
                    key, values = item.split('@')
                    value_list = [param.strip() for param in values.split(',')]
                else:
                    key = item
                    value_list = []
                self.commands[target][key] = value_list

            filename = os.path.join(LOG_DIR, f"{target}_commands.json")
            with open(filename, 'w') as fh:
                json.dump(self.commands[target], fh)
                print("Created", filename)


        i = 0
        for key, value in self.commands[target].items():
            if key != key.upper():
                continue
            button = tk.Button(
                scrollable_content,
                text=key,
                command=lambda k=key, v=value: self.button_click(k, v),
                width=18,
                wraplength=140,
                font=("Arial", DEFAULT_FONT_SIZE),
            )
            button.grid(row=i, column=0, sticky="nsew")
            i += 1

    def button_click(self, text, param):
        self.text_input.delete(0, "end")
        self.text_input.insert(0, text)
        self.param_hint.set("Parameters: [ " + ', '.join(param) + " ]")

    # noinspection PyUnusedLocal
    def enter_command(self, event):
        command = self.text_input.get()
        command = command.strip()
        if len(command):
            if len(self.history_commands) and self.history_commands[-1] == command:
                # don't append the same command again
                pass
            else:
                self.history_commands = [x for x in self.history_commands if x != command ]  # remove the command if it already exists
                self.history_commands.append(command)
                if len(self.history_commands) > 40:  # limit the history commands to 40
                    self.history_commands.pop(0)
                self.update_command_history_menu()

        self.curr_command = len(self.history_commands)
        self.send_command(command)
        self.text_input.delete(0, "end")
        self.text_input.insert(0, '')



if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='NGCT MCU/FCM firmware tool. Version 3.0')
    parser.add_argument('--enable_command_list', action='store_true', help='Enable command list in MCU tab if set')
    args = parser.parse_args()

    gui = ActargoProgrammerGUI(enable_command_list=args.enable_command_list)
    gui.run()
