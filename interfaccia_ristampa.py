import os
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox

# Cartella dove il tuo script Playwright salva i PDF
CARTELLA_PDF = os.getcwd()

# Percorso SumatraPDF (su Windows). Se usi Linux/Mac vedi la nota sotto.
SUMATRA_PATH = r"C:\Users\Utente\AppData\Local\SumatraPDF\SumatraPDF.exe"

def invia_in_stampa(percorso_file):
    if not os.path.exists(percorso_file):
        messagebox.showerror("Errore", f"File non trovato:\n{percorso_file}")
        return

    try:
        # --- WINDOWS (con SumatraPDF) ---
        subprocess.run([SUMATRA_PATH, "-print-to-default", percorso_file], check=True)
        
        # --- LINUX / MAC (decommenta la riga sotto e commenta quella sopra) ---
        # subprocess.run(["lp", percorso_file], check=True)
        
        messagebox.showinfo("Stampa Avviata", f"Inviato alla stampante:\n{os.path.basename(percorso_file)}")
    except Exception as e:
        messagebox.showerror("Errore di Stampa", f"Impossibile stampare il file:\n{e}")

def carica_ordini():
    # Pulisce la lista attuale
    for widget in frame_lista.winfo_children():
        widget.destroy()

    # Trova tutti i numeri d'ordine dai file presenti nella cartella
    ordini = set()
    for file in os.listdir(CARTELLA_PDF):
        if file.startswith("ldv_") and file.endswith(".pdf"):
            ordini.add(file.replace("ldv_", "").replace(".pdf", ""))
        elif file.startswith("ordine_") and file.endswith(".pdf"):
            ordini.add(file.replace("ordine_", "").replace(".pdf", ""))

    if not ordini:
        tk.Label(frame_lista, text="Nessun ordine trovato nella cartella.", font=("Arial", 10)).pack(pady=20)
        return

    # Crea una riga per ogni ordine (dal più recente al più vecchio)
    for ordine in sorted(ordini, reverse=True):
        riga = tk.Frame(frame_lista, pady=5, padx=10, bd=1, relief="solid")
        riga.pack(fill="x", pady=3, padx=5)

        # Numero Ordine a sinistra
        lbl_ordine = tk.Label(riga, text=f"Ordine #{ordine}", font=("Arial", 11, "bold"), width=18, anchor="w")
        lbl_ordine.pack(side="left")

        path_ordine = os.path.join(CARTELLA_PDF, f"ordine_{ordine}.pdf")
        path_ldv = os.path.join(CARTELLA_PDF, f"ldv_{ordine}.pdf")

        # Pulsante Ristampa Ordine
        btn_ordine = tk.Button(
            riga,
            text="📄 Ristampa Ordine",
            bg="#e1f5fe",
            state="normal" if os.path.exists(path_ordine) else "disabled",
            command=lambda p=path_ordine: invia_in_stampa(p)
        )
        btn_ordine.pack(side="left", padx=5)

        # Pulsante Ristampa LDV
        btn_ldv = tk.Button(
            riga,
            text="🚚 Ristampa LDV",
            bg="#e8f5e9",
            state="normal" if os.path.exists(path_ldv) else "disabled",
            command=lambda p=path_ldv: invia_in_stampa(p)
        )
        btn_ldv.pack(side="left", padx=5)

# --- Configurazione Finestra Principale ---
root = tk.Tk()
root.title("Gestione Ristampe Ordini e LDV")
root.geometry("480x500")

# Barra superiore con pulsante Aggiorna
top_bar = tk.Frame(root, pady=10)
top_bar.pack(fill="x")

tk.Label(top_bar, text="Storico Ordini Elaborati", font=("Arial", 13, "bold")).pack(side="left", padx=15)
tk.Button(top_bar, text="🔄 Aggiorna Lista", command=carica_ordini).pack(side="right", padx=15)

# Area scrollabile per la lista
canvas = tk.Canvas(root)
scrollbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
frame_lista = tk.Frame(canvas)

frame_lista.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
canvas.create_window((0, 0), window=frame_lista, anchor="nw")
canvas.configure(yscrollcommand=scrollbar.set)

canvas.pack(side="left", fill="both", expand=True)
scrollbar.pack(side="right", fill="y")

# Caricamento iniziale
carica_ordini()
root.mainloop()

