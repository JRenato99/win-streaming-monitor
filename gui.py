import tkinter as tk
from tkinter import messagebox, ttk, scrolledtext
import os
import json
import time
import threading

ENV_FILE = '.env'
STATUS_FILE = 'status.json'
LOG_FILE = 'monitor.log'

def load_env():
    env_vars = {}
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, val = line.split('=', 1)
                    env_vars[key] = val
    return env_vars

def save_env(env_vars):
    with open(ENV_FILE, 'w') as f:
        for key, val in env_vars.items():
            f.write(f"{key}={val}\n")

class ConfigApp:
    def __init__(self, root):
        self.root = root
        self.root.title("WIN TV Monitoring Dashboard")
        self.root.geometry("600x700")
        
        self.env_vars = load_env()
        self.entries = {}
        
        # Tabs
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(expand=True, fill="both")
        
        self.tab_config = ttk.Frame(self.notebook)
        self.tab_dash = ttk.Frame(self.notebook)
        
        self.notebook.add(self.tab_config, text="Configuración")
        self.notebook.add(self.tab_dash, text="Dashboard en Vivo")
        
        self.build_config_ui()
        self.build_dash_ui()
        
        # Start background update for dashboard
        self.update_dash()
        
    def build_config_ui(self):
        container = ttk.Frame(self.tab_config, padding=10)
        container.pack(fill="both", expand=True)
        
        fields = [
            ("Credenciales WIN TV", None),
            ("WIN_EMAIL", "Correo de WIN TV"),
            ("WIN_PASSWORD", "Contraseña"),
            ("WIN_PROFILE", "Nombre del Perfil"),
            
            ("Umbrales de Alerta", None),
            ("MAX_BUFFER_MS", "Tiempo Máx Zapping (ms)"),
            ("MIN_LOUDNESS_LUFS", "Volumen Mínimo (LUFS)"),
            ("BLACK_SCREEN_PERCENTAGE", "Tolerancia Pantalla Negra (%)"),
            
            ("Telegram (Opcional)", None),
            ("TELEGRAM_BOT_TOKEN", "Bot Token"),
            ("TELEGRAM_CHAT_ID", "Chat ID")
        ]
        
        row = 0
        for key, label in fields:
            if label is None:
                tk.Label(container, text=key, font=("Helvetica", 11, "bold"), pady=10).grid(row=row, column=0, columnspan=2, sticky="w")
                row += 1
            else:
                tk.Label(container, text=label).grid(row=row, column=0, sticky="e", padx=5, pady=2)
                entry = tk.Entry(container, width=40)
                if key in self.env_vars:
                    entry.insert(0, self.env_vars[key])
                entry.grid(row=row, column=1, padx=5, pady=2)
                self.entries[key] = entry
                row += 1
                
        tk.Button(container, text="Guardar Configuración", command=self.save_config, bg="#4CAF50", fg="white", font=("Helvetica", 10, "bold"), pady=5).grid(row=row, column=0, columnspan=2, pady=20)

    def build_dash_ui(self):
        self.dash_container = ttk.Frame(self.tab_dash, padding=10)
        self.dash_container.pack(fill="both", expand=True)
        
        # Status labels
        self.lbl_status_title = tk.Label(self.dash_container, text="Estado Actual", font=("Helvetica", 14, "bold"))
        self.lbl_status_title.pack(pady=10)
        
        info_frame = ttk.Frame(self.dash_container)
        info_frame.pack(fill="x")
        
        self.val_channel = tk.StringVar(value="Esperando...")
        self.val_event = tk.StringVar(value="---")
        self.val_time = tk.StringVar(value="---")
        
        tk.Label(info_frame, text="Canal:", font=("Helvetica", 10, "bold")).grid(row=0, column=0, sticky="e", padx=5)
        tk.Label(info_frame, textvariable=self.val_channel, fg="blue").grid(row=0, column=1, sticky="w")
        
        tk.Label(info_frame, text="Último Evento:", font=("Helvetica", 10, "bold")).grid(row=1, column=0, sticky="e", padx=5)
        tk.Label(info_frame, textvariable=self.val_event).grid(row=1, column=1, sticky="w")
        
        tk.Label(info_frame, text="Timestamp:", font=("Helvetica", 10, "bold")).grid(row=2, column=0, sticky="e", padx=5)
        tk.Label(info_frame, textvariable=self.val_time).grid(row=2, column=1, sticky="w")
        
        # Metrics frame
        metrics_frame = ttk.LabelFrame(self.dash_container, text=" Últimas Métricas ", padding=10)
        metrics_frame.pack(fill="x", pady=15)
        
        self.val_buffer = tk.StringVar(value="N/A")
        self.val_loudness = tk.StringVar(value="N/A")
        self.val_black = tk.StringVar(value="N/A")
        self.val_res = tk.StringVar(value="N/A")
        
        tk.Label(metrics_frame, text="Zapping (ms):").grid(row=0, column=0, sticky="e")
        tk.Label(metrics_frame, textvariable=self.val_buffer, font=("Helvetica", 10, "bold")).grid(row=0, column=1, sticky="w", padx=10)
        
        tk.Label(metrics_frame, text="Loudness (LUFS):").grid(row=1, column=0, sticky="e")
        tk.Label(metrics_frame, textvariable=self.val_loudness, font=("Helvetica", 10, "bold")).grid(row=1, column=1, sticky="w", padx=10)
        
        tk.Label(metrics_frame, text="Black Screen %:").grid(row=2, column=0, sticky="e")
        tk.Label(metrics_frame, textvariable=self.val_black, font=("Helvetica", 10, "bold")).grid(row=2, column=1, sticky="w", padx=10)
        
        tk.Label(metrics_frame, text="Resolución:").grid(row=3, column=0, sticky="e")
        tk.Label(metrics_frame, textvariable=self.val_res, font=("Helvetica", 10, "bold")).grid(row=3, column=1, sticky="w", padx=10)
        
        # Log view
        tk.Label(self.dash_container, text="Logs Recientes (monitor.log)", font=("Helvetica", 10, "bold")).pack(anchor="w")
        self.log_area = scrolledtext.ScrolledText(self.dash_container, height=10, font=("Courier", 9))
        self.log_area.pack(fill="both", expand=True, pady=5)
        
    def update_dash(self):
        # Update Status from status.json
        if os.path.exists(STATUS_FILE):
            try:
                with open(STATUS_FILE, 'r') as f:
                    status = json.load(f)
                    self.val_channel.set(status.get('current_channel', 'N/A'))
                    self.val_event.set(status.get('last_event', 'N/A'))
                    self.val_time.set(status.get('timestamp', 'N/A'))
                    
                    metrics = status.get('last_metrics')
                    if metrics:
                        self.val_buffer.set(f"{metrics.get('buffer_ms', 'N/A')} ms")
                        self.val_loudness.set(f"{metrics.get('loudness_lufs', 'N/A')} LUFS")
                        self.val_black.set(f"{metrics.get('black_screen_percentage', 'N/A')}%")
                        res_w = metrics.get('resolution_width')
                        res_h = metrics.get('resolution_height')
                        self.val_res.set(f"{res_w}x{res_h}" if res_w else "N/A")
            except:
                pass
                
        # Update Logs
        if os.path.exists(LOG_FILE):
            try:
                with open(LOG_FILE, 'r') as f:
                    lines = f.readlines()
                    last_lines = "".join(lines[-15:])
                    self.log_area.delete('1.0', tk.END)
                    self.log_area.insert(tk.END, last_lines)
                    self.log_area.see(tk.END)
            except:
                pass
                
        # Schedule next update
        self.root.after(2000, self.update_dash)

    def save_config(self):
        for key, entry in self.entries.items():
            self.env_vars[key] = entry.get()
        save_env(self.env_vars)
        messagebox.showinfo("Éxito", "Configuración guardada correctamente.")

if __name__ == "__main__":
    root = tk.Tk()
    app = ConfigApp(root)
    root.mainloop()
