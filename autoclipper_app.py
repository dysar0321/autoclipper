#!/usr/bin/env python3
"""Desktop GUI wrapper for the offline short-form video clipper."""
from __future__ import annotations

import argparse
import queue
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
import tkinter as tk

PROJECT_DIR = Path(__file__).resolve().parent
CLI_SCRIPT = PROJECT_DIR / "autoclipper.py"
CONFIG_PATH = PROJECT_DIR / "config.yaml"


class AutoclipperApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Autoclipper")
        self.geometry("820x640")
        self.minsize(760, 560)
        self.configure(bg="#101418")

        self.process: subprocess.Popen[str] | None = None
        self.output_queue: queue.Queue[str] = queue.Queue()
        self._thread_stop = False

        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.style.configure("TFrame", background="#101418")
        self.style.configure("TLabel", background="#101418", foreground="#e5eef7")
        self.style.configure("TEntry", fieldbackground="#19242d", foreground="#e5eef7")
        self.style.configure("TButton", background="#1d7cf2", foreground="#ffffff")
        self.style.map("TButton", background=[("active", "#2b8af5")])
        self.style.configure("TCombobox", fieldbackground="#19242d", foreground="#e5eef7")
        self.style.configure("TCheckbutton", background="#101418", foreground="#e5eef7")
        self.style.configure("Horizontal.TProgressbar", background="#27c59a")

        self.main = ttk.Frame(self, padding=18)
        self.main.pack(fill=tk.BOTH, expand=True)

        title = ttk.Label(self.main, text="Autoclipper", font=("Avenir", 20, "bold"))
        title.pack(anchor="w", pady=(0, 14))

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar(value=str(PROJECT_DIR / "output"))
        self.clip_count_var = tk.IntVar(value=3)
        self.whisper_var = tk.StringVar(value="base")
        self.device_var = tk.StringVar(value="cpu")
        self.compute_var = tk.StringVar(value="int8")
        self.no_llm_var = tk.BooleanVar(value=False)

        self.build_field("Input video", self.input_var, self.select_input)
        self.build_field("Output folder", self.output_var, self.select_output)

        opts = ttk.Frame(self.main)
        opts.pack(fill=tk.X, pady=(8, 10))

        ttk.Label(opts, text="Clips:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=6)
        ttk.Spinbox(opts, from_=1, to=20, textvariable=self.clip_count_var, width=8).grid(row=0, column=1, sticky="w", padx=(0, 18))

        ttk.Label(opts, text="Whisper:").grid(row=0, column=2, sticky="w", padx=(0, 8), pady=6)
        whisper_box = ttk.Combobox(opts, textvariable=self.whisper_var, values=["tiny", "base", "small"], state="readonly", width=10)
        whisper_box.grid(row=0, column=3, sticky="w", padx=(0, 18))

        ttk.Label(opts, text="Device:").grid(row=0, column=4, sticky="w", padx=(0, 8), pady=6)
        device_box = ttk.Combobox(opts, textvariable=self.device_var, values=["cpu", "cuda"], state="readonly", width=10)
        device_box.grid(row=0, column=5, sticky="w", padx=(0, 18))

        ttk.Label(opts, text="Compute:").grid(row=0, column=6, sticky="w", padx=(0, 8), pady=6)
        compute_box = ttk.Combobox(opts, textvariable=self.compute_var, values=["int8", "float16"], state="readonly", width=10)
        compute_box.grid(row=0, column=7, sticky="w")

        check = ttk.Checkbutton(self.main, text="Disable local Ollama scoring", variable=self.no_llm_var)
        check.pack(anchor="w", pady=(0, 10))

        button_row = ttk.Frame(self.main)
        button_row.pack(fill=tk.X, pady=(0, 10))

        self.start_button = ttk.Button(button_row, text="Start clipping", command=self.start_job)
        self.start_button.pack(side=tk.LEFT, padx=(0, 8))

        self.cancel_button = ttk.Button(button_row, text="Cancel", command=self.cancel_job, state="disabled")
        self.cancel_button.pack(side=tk.LEFT)

        self.open_output_button = ttk.Button(button_row, text="Open output folder", command=self.open_output_folder)
        self.open_output_button.pack(side=tk.LEFT, padx=(8, 0))

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(self.main, textvariable=self.status_var, foreground="#a7f3d0").pack(anchor="w", pady=(0, 8))

        self.progress = ttk.Progressbar(self.main, mode="indeterminate", length=400)
        self.progress.pack(fill=tk.X, pady=(0, 10))

        self.log_box = scrolledtext.ScrolledText(self.main, wrap=tk.WORD, height=24, bg="#0f1720", fg="#dfeaf6", insertbackground="#dfeaf6")
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self.log_box.configure(state="disabled")

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(200, self.poll_queue)

    def build_field(self, label_text: str, variable: tk.StringVar, button_action) -> None:
        frame = ttk.Frame(self.main)
        frame.pack(fill=tk.X, pady=6)

        ttk.Label(frame, text=label_text, width=14, anchor="w").pack(side=tk.LEFT)
        entry = ttk.Entry(frame, textvariable=variable, width=62)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        ttk.Button(frame, text="Browse", command=button_action).pack(side=tk.RIGHT)

    def select_input(self) -> None:
        path = filedialog.askopenfilename(
            title="Select a source video",
            filetypes=[
                ("Video files", "*.mp4 *.mkv *.mov *.webm *.avi"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.input_var.set(path)

    def select_output(self) -> None:
        directory = filedialog.askdirectory(title="Choose output folder")
        if directory:
            self.output_var.set(directory)

    def append_log(self, message: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert(tk.END, message + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state="disabled")

    def reset_for_run(self) -> None:
        self.progress.stop()
        self.start_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.status_var.set("Processing...")
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state="disabled")

    def validate_inputs(self) -> tuple[Path, Path] | None:
        input_path = Path(self.input_var.get()).expanduser()
        output_dir = Path(self.output_var.get()).expanduser()

        if not input_path.exists():
            messagebox.showerror("Missing input", "Please choose a valid video file.")
            return None
        if not input_path.is_file():
            messagebox.showerror("Invalid input", "The input path must be a file.")
            return None

        output_dir.mkdir(parents=True, exist_ok=True)
        if not output_dir.exists():
            messagebox.showerror("Invalid output", "The output folder could not be created.")
            return None

        if input_path.suffix.lower() not in {".mp4", ".mkv", ".mov", ".webm", ".avi"}:
            messagebox.showwarning("Unexpected file type", "This app expects a local video file.")

        return input_path, output_dir

    def start_job(self) -> None:
        selection = self.validate_inputs()
        if selection is None:
            return
        input_path, output_dir = selection

        self.reset_for_run()
        self.progress.start(12)
        self.append_log(f"Starting: {input_path}")
        self.append_log(f"Output folder: {output_dir}")

        command = [
            sys.executable,
            str(CLI_SCRIPT),
            "--input",
            str(input_path),
            "--clips",
            str(self.clip_count_var.get()),
            "--output",
            str(output_dir),
            "--config",
            str(CONFIG_PATH),
            "--whisper-model",
            self.whisper_var.get(),
            "--device",
            self.device_var.get(),
            "--compute-type",
            self.compute_var.get(),
        ]
        if self.no_llm_var.get():
            command.append("--no-llm")

        self.process = subprocess.Popen(
            command,
            cwd=str(PROJECT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self.read_process_output, daemon=True).start()

    def read_process_output(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        for line in self.process.stdout:
            self.output_queue.put(line.rstrip())
        self.output_queue.put("__PROCESS_DONE__")

    def poll_queue(self) -> None:
        while True:
            try:
                item = self.output_queue.get_nowait()
            except queue.Empty:
                break
            if item == "__PROCESS_DONE__":
                self.on_process_complete()
                continue
            self.append_log(item)

        if self.process is not None and self.process.poll() is not None:
            self.on_process_complete()
        self.after(200, self.poll_queue)

    def on_process_complete(self) -> None:
        self.progress.stop()
        self.start_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")

        if self.process is not None:
            exit_code = self.process.wait()
            if exit_code == 0:
                self.status_var.set("Finished successfully")
                self.append_log("Processing complete.")
            else:
                self.status_var.set(f"Process exited with code {exit_code}")
                self.append_log("Processing stopped with an error.")
        else:
            self.status_var.set("Ready")

        self.process = None

    def cancel_job(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.append_log("Cancel requested.")
            self.status_var.set("Cancelling...")

    def open_output_folder(self) -> None:
        output_dir = Path(self.output_var.get()).expanduser()
        if output_dir.exists():
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(output_dir)])
            elif sys.platform.startswith("win"):
                subprocess.Popen(["explorer", str(output_dir)])
            else:
                subprocess.Popen(["xdg-open", str(output_dir)])
        else:
            messagebox.showwarning("Folder missing", "The output folder does not exist yet.")

    def on_close(self) -> None:
        if self.process is not None:
            self.process.terminate()
        self.destroy()


def main() -> int:
    parser = argparse.ArgumentParser(description="Desktop UI for the offline Autoclipper CLI.")
    parser.parse_args()
    app = AutoclipperApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
