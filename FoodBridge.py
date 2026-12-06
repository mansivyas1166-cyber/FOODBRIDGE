import tkinter as tk
from tkinter import ttk, messagebox
import sqlite3
import hashlib
from datetime import datetime

DB = "foodbridge.db"

# ---------------- COLORS ----------------
# FoodBridge visual theme: deep teal, warm ivory and terracotta accents
BG = "#497392"
NAVY = "#173B3A"
BLUE = "#2C6863"
GREEN = "#C46A45"
WHITE = "#FFFEFA"
TEXT = "#243635"
GREY = "#E5D9D5"
RED = "#A8433D"
GOLD = "#E3B567"
MUTED = "#71817B"


# ---------------- DATABASE ----------------
class Database:
    def __init__(self):
        self.create_tables()
        self.create_admin()

    def connect(self):
        con = sqlite3.connect(DB)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        return con

    def password_hash(self, password):
        return hashlib.pbkdf2_hmac(
            "sha256", password.encode(), b"FoodBridgeSalt2026", 120000
        ).hex()

    def create_tables(self):
        with self.connect() as con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL,
                phone TEXT,
                email TEXT,
                status TEXT DEFAULT 'Active',
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS donations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                donor_id INTEGER,
                food_name TEXT,
                quantity REAL,
                unit TEXT,
                food_type TEXT,
                prepared_date TEXT,
                expiry_date TEXT,
                pickup_address TEXT,
                notes TEXT,
                status TEXT DEFAULT 'Available',
                created_at TEXT,
                FOREIGN KEY(donor_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS food_requests(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ngo_id INTEGER,
                food_name TEXT,
                quantity REAL,
                unit TEXT,
                people INTEGER,
                required_date TEXT,
                address TEXT,
                notes TEXT,
                status TEXT DEFAULT 'Pending',
                created_at TEXT,
                FOREIGN KEY(ngo_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS donation_matches(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                donation_id INTEGER,
                request_id INTEGER,
                admin_id INTEGER,
                quantity REAL,
                status TEXT DEFAULT 'Matched',
                created_at TEXT,
                FOREIGN KEY(donation_id) REFERENCES donations(id),
                FOREIGN KEY(request_id) REFERENCES food_requests(id)
            );

            CREATE TABLE IF NOT EXISTS distributions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id INTEGER UNIQUE,
                volunteer_id INTEGER,
                assigned_by INTEGER,
                status TEXT DEFAULT 'Pending Assignment',
                remarks TEXT,
                delivered_at TEXT,
                FOREIGN KEY(match_id) REFERENCES donation_matches(id)
            );
            """)

            # Add columns safely for databases created by an earlier version.
            donation_columns = {
                row["name"] for row in con.execute("PRAGMA table_info(donations)")
            }
            if "remaining_quantity" not in donation_columns:
                con.execute("ALTER TABLE donations ADD COLUMN remaining_quantity REAL")
            con.execute("""
                UPDATE donations
                SET remaining_quantity = CASE
                    WHEN status='Matched' THEN 0
                    ELSE quantity
                END
                WHERE remaining_quantity IS NULL
            """)
            # Normalize existing food names so EGG, egg and Egg appear consistently.
            for table in ("donations", "food_requests"):
                rows = con.execute(
                    f"SELECT id, food_name FROM {table} WHERE food_name IS NOT NULL"
                ).fetchall()
                for row in rows:
                    normalized_name = " ".join(row["food_name"].strip().split()).title()
                    con.execute(
                        f"UPDATE {table} SET food_name=? WHERE id=?",
                        (normalized_name, row["id"])
                    )

    def match_request(self, request_id, admin_id):
        """Allocate a request across as many compatible donations as needed."""
        with self.connect() as con:
            request = con.execute(
                "SELECT * FROM food_requests WHERE id=?", (request_id,)
            ).fetchone()

            if not request:
                raise ValueError("The selected request was not found.")

            already_matched = con.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS total "
                "FROM donation_matches WHERE request_id=?", (request_id,)
            ).fetchone()["total"]

            needed = float(request["quantity"]) - float(already_matched)
            if needed <= 0:
                con.execute(
                    "UPDATE food_requests SET status='Matched' WHERE id=?",
                    (request_id,)
                )
                return [], 0.0

            donations = con.execute("""
                SELECT * FROM donations
                WHERE LOWER(TRIM(food_name))=LOWER(TRIM(?))
                  AND LOWER(TRIM(unit))=LOWER(TRIM(?))
                  AND COALESCE(remaining_quantity, quantity)>0
                ORDER BY id
            """, (request["food_name"], request["unit"])).fetchall()

            allocations = []
            for donation in donations:
                if needed <= 0:
                    break

                available = float(
                    donation["remaining_quantity"]
                    if donation["remaining_quantity"] is not None
                    else donation["quantity"]
                )
                allocated = min(available, needed)
                if allocated <= 0:
                    continue

                cur = con.execute("""
                    INSERT INTO donation_matches
                    (donation_id, request_id, admin_id, quantity, status, created_at)
                    VALUES (?, ?, ?, ?, 'Matched', ?)
                """, (
                    donation["id"], request_id, admin_id,
                    allocated, self.now()
                ))
                match_id = cur.lastrowid

                con.execute("""
                    INSERT INTO distributions(match_id, assigned_by, status)
                    VALUES (?, ?, 'Pending Assignment')
                """, (match_id, admin_id))

                remaining = max(0.0, available - allocated)
                donation_status = "Matched" if remaining <= 0 else "Available"
                con.execute("""
                    UPDATE donations
                    SET remaining_quantity=?, status=?
                    WHERE id=?
                """, (remaining, donation_status, donation["id"]))

                allocations.append({
                    "donation_id": donation["id"],
                    "quantity": allocated
                })
                needed = max(0.0, needed - allocated)

            fulfilled = float(request["quantity"]) - needed
            if needed <= 0.0000001:
                request_status = "Matched"
                needed = 0.0
            elif fulfilled > 0:
                request_status = "Partially Matched"
            else:
                request_status = "Pending"

            con.execute(
                "UPDATE food_requests SET status=? WHERE id=?",
                (request_status, request_id)
            )

            return allocations, needed

    def create_admin(self):
        with self.connect() as con:
            admin = con.execute(
                "SELECT id FROM users WHERE username='admin'"
            ).fetchone()
            if not admin:
                con.execute("""
                    INSERT INTO users
                    (name,username,password,role,status,created_at)
                    VALUES(?,?,?,?,?,?)
                """, (
                    "System Administrator", "admin",
                    self.password_hash("admin123"), "Admin",
                    "Active", self.now()
                ))

    @staticmethod
    def now():
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def query(self, sql, values=()):
        with self.connect() as con:
            return [dict(row) for row in con.execute(sql, values).fetchall()]

    def one(self, sql, values=()):
        with self.connect() as con:
            row = con.execute(sql, values).fetchone()
            return dict(row) if row else None

    def execute(self, sql, values=()):
        with self.connect() as con:
            cur = con.execute(sql, values)
            return cur.lastrowid

    def register(self, name, username, password, role, phone, email):
        status = "Pending" if role == "NGO" else "Active"
        self.execute("""
            INSERT INTO users
            (name,username,password,role,phone,email,status,created_at)
            VALUES(?,?,?,?,?,?,?,?)
        """, (
            name, username, self.password_hash(password), role,
            phone, email, status, self.now()
        ))

    def login(self, username, password, role):
        user = self.one("""
            SELECT * FROM users
            WHERE username=? AND role=? AND status='Active'
        """, (username, role))
        if user and user["password"] == self.password_hash(password):
            return user
        return None

    def counts(self):
        return {
            "Users": self.one("SELECT COUNT(*) n FROM users")["n"],
            "Donations": self.one("SELECT COUNT(*) n FROM donations")["n"],
            "Requests": self.one("SELECT COUNT(*) n FROM food_requests")["n"],
            "Matches": self.one("SELECT COUNT(*) n FROM donation_matches")["n"]
        }


# ---------------- APPLICATION ----------------
class FoodBridge:
    def __init__(self, root):
        self.root = root
        self.db = Database()
        self.user = None
        self.root.title("FoodBridge – Food Donation Management System")
        self.root.geometry("1220x760")
        self.root.minsize(980, 650)
        self.root.configure(bg=BG)
        self.style()
        self.login_screen()

    def style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Treeview", background=WHITE, foreground=TEXT,
            rowheight=34, fieldbackground=WHITE,
            font=("Segoe UI", 10), borderwidth=0
        )
        style.configure(
            "Treeview.Heading", background=NAVY,
            foreground=WHITE, font=("Segoe UI", 10, "bold"),
            padding=(10, 10), relief="flat"
        )
        style.map(
            "Treeview",
            background=[("selected", "#D8E9E3")],
            foreground=[("selected", NAVY)]
        )
        style.configure("TCombobox", padding=8, font=("Segoe UI", 10))
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", WHITE)],
            foreground=[("readonly", TEXT)]
        )

    def clear(self):
        for widget in self.root.winfo_children():
            widget.destroy()

    def heading(self, parent, title, subtitle=""):
        title_row = tk.Frame(parent, bg=BG)
        title_row.pack(fill="x", pady=(4, 3))
        tk.Frame(title_row, bg=GREEN, width=6, height=34).pack(
            side="left", padx=(0, 11), pady=2
        )
        tk.Label(
            title_row, text=title, bg=BG, fg=NAVY,
            font=("Segoe UI", 23, "bold")
        ).pack(side="left", anchor="center")
        if subtitle:
            tk.Label(
                parent, text=subtitle, bg=BG, fg=MUTED,
                font=("Segoe UI", 10)
            ).pack(anchor="w", pady=(2, 17), padx=(17, 0))

    def button(self, parent, text, command, color=BLUE):
        btn = tk.Button(
            parent, text=text, command=command,
            bg=color, fg=WHITE, activebackground=NAVY,
            activeforeground=WHITE, relief="flat",
            font=("Segoe UI", 10, "bold"),
            padx=15, pady=10, cursor="hand2",
            bd=0, highlightthickness=0
        )
        btn.bind("<Enter>", lambda event: btn.configure(bg=NAVY))
        btn.bind("<Leave>", lambda event: btn.configure(bg=color))
        return btn

    def label(self, parent, text):
        tk.Label(
            parent, text=text, bg=WHITE, fg=TEXT,
            font=("Arial", 10, "bold")
        ).pack(anchor="w", pady=(8, 3))

    def entry(self, parent, show=None):
        item = tk.Entry(
            parent, font=("Arial", 11), relief="solid",
            bd=1, show=show
        )
        item.pack(fill="x", ipady=9)
        return item

    def food_logo(self, parent, size=56, background=WHITE):
        """Draw a small food-bowl illustration with Tkinter Canvas (no FB initials)."""
        canvas = tk.Canvas(
            parent, width=size, height=size, bg=background,
            highlightthickness=0, bd=0
        )
        scale = size / 56
        def coords(values):
            return tuple(v * scale for v in values)
        # Plate and bowl
        canvas.create_oval(*coords((5, 7, 51, 49)), fill="#F4E9D6", outline="#D6C5A8", width=1.5)
        canvas.create_arc(*coords((11, 16, 45, 43)), start=180, extent=180,
                          style="pieslice", fill="#FFFFFF", outline="#315B50", width=2)
        canvas.create_line(*coords((11, 29, 45, 29)), fill="#315B50", width=1.5)
        # Food: rice/vegetables
        canvas.create_oval(*coords((17, 15, 27, 25)), fill="#E7A64B", outline="")
        canvas.create_oval(*coords((27, 13, 37, 24)), fill="#C96B45", outline="")
        canvas.create_oval(*coords((23, 20, 34, 29)), fill="#7B9B59", outline="")
        canvas.create_oval(*coords((15, 22, 23, 29)), fill="#E7C66A", outline="")
        canvas.create_oval(*coords((34, 21, 41, 28)), fill="#7B9B59", outline="")
        # Leaf accents
        canvas.create_oval(*coords((20, 9, 28, 19)), fill="#5F8A62", outline="")
        canvas.create_oval(*coords((29, 8, 37, 18)), fill="#83A66A", outline="")
        return canvas

    # ---------------- LOGIN ----------------
    def login_screen(self):
        self.clear()
        outer = tk.Frame(self.root, bg="#4C6E80")
        outer.pack(fill="both", expand=True)

        panel = tk.Frame(outer, bg=WHITE, padx=42, pady=36, highlightbackground=GREY, highlightthickness=1)
        panel.place(relx=.5, rely=.5, anchor="center", width=430)

        self.food_logo(panel, 66, WHITE).pack(pady=(0, 5))
        tk.Label(
            panel, text="FoodBridge", bg=WHITE, fg=NAVY,
            font=("Georgia", 30, "bold")
        ).pack()

        tk.Label(
            panel, text="FOOD DONATION MANAGEMENT SYSTEM",
            bg=WHITE, fg=GREEN, font=("Segoe UI", 9, "bold")
        ).pack(pady=(2, 18))

        self.label(panel, "Username")
        username = self.entry(panel)

        self.label(panel, "Password")
        password = self.entry(panel, "*")

        self.label(panel, "Login as")
        role = ttk.Combobox(
            panel, values=["Admin", "Donor", "NGO", "Volunteer"],
            state="readonly"
        )
        role.set("Donor")
        role.pack(fill="x", ipady=5)

        def login():
            if not username.get().strip() or not password.get():
                messagebox.showwarning("Required", "Enter username and password.")
                return

            account = self.db.login(
                username.get().strip(), password.get(), role.get()
            )
            if account:
                self.user = account
                self.dashboard()
            else:
                messagebox.showerror(
                    "Login Failed",
                    "Incorrect login details or account awaiting approval."
                )

        self.button(panel, "LOGIN", login, GREEN).pack(fill="x", pady=(20, 8))
        self.button(
            panel, "CREATE NEW ACCOUNT", self.register_screen, NAVY
        ).pack(fill="x")

        tk.Label(
           
            bg=WHITE, fg="#64748B", font=("Arial", 8)
        ).pack(pady=(15, 0))

    # ---------------- REGISTRATION ----------------
    def register_screen(self):
        self.clear()
        main = tk.Frame(self.root, bg=BG, padx=60, pady=25)
        main.pack(fill="both", expand=True)

        self.heading(main, "Create New Account",
                     "Register as Donor, NGO or Volunteer")

        form = tk.Frame(main, bg=WHITE, padx=30, pady=20)
        form.pack(fill="x", padx=100)
        form.grid_columnconfigure(0, weight=1, uniform="reg")
        form.grid_columnconfigure(1, weight=1, uniform="reg")

        fields = {}
        registration_names = ["Full Name", "Username", "Password", "Phone", "Email"]
        for index, name in enumerate(registration_names):
            row, col = divmod(index, 2)
            cell = tk.Frame(form, bg=WHITE)
            cell.grid(row=row, column=col, sticky="ew", padx=8, pady=3)
            self.label(cell, name)
            fields[name] = self.entry(
                cell, "*" if name == "Password" else None
            )

        role_cell = tk.Frame(form, bg=WHITE)
        role_cell.grid(row=2, column=1, sticky="ew", padx=8, pady=3)
        self.label(role_cell, "Account Type")
        role = ttk.Combobox(
            role_cell, values=["Donor", "NGO", "Volunteer"],
            state="readonly"
        )
        role.set("Donor")
        role.pack(fill="x", ipady=5)

        def submit():
            name = fields["Full Name"].get().strip()
            username = fields["Username"].get().strip()
            password = fields["Password"].get()

            if not name or not username or not password:
                messagebox.showwarning(
                    "Required", "Name, username and password are required."
                )
                return

            if len(password) < 6:
                messagebox.showwarning(
                    "Password", "Password must contain at least 6 characters."
                )
                return

            try:
                self.db.register(
                    name, username, password, role.get(),
                    fields["Phone"].get().strip(),
                    fields["Email"].get().strip()
                )
                if role.get() == "NGO":
                    messagebox.showinfo(
                        "Registration",
                        "NGO account created. Admin approval is required."
                    )
                else:
                    messagebox.showinfo(
                        "Registration", "Account created successfully."
                    )
                self.login_screen()
            except sqlite3.IntegrityError:
                messagebox.showerror(
                    "Username", "This username is already registered."
                )

        self.button(form, "REGISTER", submit, GREEN).grid(
            row=3, column=0, columnspan=2, sticky="ew", padx=8, pady=(16, 6)
        )
        self.button(form, "BACK TO LOGIN", self.login_screen, NAVY).grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 2)
        )

    # ---------------- DASHBOARD ----------------
    def dashboard(self):
        self.clear()

        header = tk.Frame(self.root, bg=NAVY, height=82, padx=26)
        header.pack(fill="x")
        header.pack_propagate(False)

        brand = tk.Frame(header, bg=NAVY)
        brand.pack(side="left", pady=12)
        self.food_logo(brand, 52, NAVY).pack(side="left", padx=(0, 12))
        brand_text = tk.Frame(brand, bg=NAVY)
        brand_text.pack(side="left")
        tk.Label(
            brand_text, text="FoodBridge – Food Donation Management System",
            bg=NAVY, fg=WHITE, font=("Segoe UI", 15, "bold")
        ).pack(anchor="w")
        tk.Label(
            brand_text, text="SHARE FOOD  •  SUPPORT COMMUNITIES  •  REDUCE WASTE",
            bg=NAVY, fg="#C9D9D2", font=("Segoe UI", 8, "bold")
        ).pack(anchor="w", pady=(2, 0))

        tk.Label(
            header, text=f"{self.user['name']}  /  {self.user['role']}",
            bg=NAVY, fg="#E4ECE8", font=("Segoe UI", 9, "bold")
        ).pack(side="right", padx=(12, 0))
        self.button(header, "LOG OUT", self.login_screen, RED).pack(
            side="right", pady=19
        )

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(body, bg="#E9E5DA", width=224, padx=14, pady=20)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        tk.Label(
            self.sidebar, text="WORKSPACE", bg="#E9E5DA",
            fg=MUTED, font=("Segoe UI", 9, "bold")
        ).pack(anchor="w", padx=8, pady=(2, 14))

        self.content = tk.Frame(body, bg=BG, padx=30, pady=24)
        self.content.pack(side="left", fill="both", expand=True)

        role = self.user["role"]
        menu = [("⌂   Overview", self.home)]

        if role == "Admin":
            menu += [
                ("♙   Manage Users", self.users_page),
                ("♧   All Donations", self.donations_page),
                ("▤   Food Requests", self.requests_page),
                ("⇄   Match Donations", self.match_page),
                ("➜   Distributions", self.distribution_page),
                ("▦   Reports", self.reports_page)
            ]
        elif role == "Donor":
            menu += [
                ("＋   Add Donation", self.add_donation_page),
                ("▤   My Donations", self.my_donations_page)
            ]
        elif role == "NGO":
            menu += [
                ("＋   Create Request", self.add_request_page),
                ("▤   My Requests", self.my_requests_page),
                ("♧   Available Food", self.available_page)
            ]
        elif role == "Volunteer":
            menu += [("➜   My Assignments", self.volunteer_page)]

        for text, command in menu:
            self.button(
                self.sidebar, text, command, NAVY
            ).pack(fill="x", pady=5)

        tk.Frame(self.sidebar, bg=GOLD, height=3).pack(
            fill="x", side="bottom", pady=(12, 3)
        )
        tk.Label(
            self.sidebar, text="FOOD WITH PURPOSE",
            bg="#E9E5DA", fg=MUTED, font=("Georgia", 9, "italic")
        ).pack(side="bottom", anchor="w", pady=(0, 5))

        self.home()

    def page(self, title, subtitle=""):
        for widget in self.content.winfo_children():
            widget.destroy()
        self.heading(self.content, title, subtitle)

    def home(self):
        self.page("Dashboard", "FoodBridge system overview")

        counts = self.db.counts()
        cards = tk.Frame(self.content, bg=BG)
        cards.pack(fill="x", pady=10)

        for title, value in counts.items():
            card = tk.Frame(
                cards, bg=WHITE, padx=18, pady=16,
                highlightbackground=GREY, highlightthickness=1
            )
            card.pack(side="left", fill="both", expand=True, padx=5)

            tk.Label(
                card, text=title, bg=WHITE, fg="#64748B",
                font=("Arial", 10, "bold")
            ).pack(anchor="w")
            tk.Label(
                card, text=str(value), bg=WHITE, fg=GREEN,
                font=("Arial", 24, "bold")
            ).pack(anchor="w", pady=(5, 0))

        info = tk.Frame(self.content, bg=WHITE, padx=22, pady=22)
        info.pack(fill="x", pady=20)

        tk.Label(
            info, text="Welcome to FoodBridge",
            bg=WHITE, fg=NAVY, font=("Arial", 17, "bold")
        ).pack(anchor="w")

        messages = {
            "Admin": "Manage users, donations, food requests, matching and distributions.",
            "Donor": "Add surplus food donations and check your donation records.",
            "NGO": "Submit food requirements and view available food donations.",
            "Volunteer": "View your assigned deliveries and update their status."
        }

        tk.Label(
            info, text=messages[self.user["role"]],
            bg=WHITE, fg=TEXT, font=("Arial", 11),
            wraplength=750, justify="left"
        ).pack(anchor="w", pady=10)

    # ---------------- TABLE VIEW ----------------
    def table(self, columns, rows):
        frame = tk.Frame(self.content, bg=WHITE)
        frame.pack(fill="both", expand=True)

        tree = ttk.Treeview(
            frame, columns=columns, show="headings", height=15
        )

        for col in columns:
            tree.heading(col, text=col.replace("_", " ").title())
            tree.column(col, width=130, minwidth=80, anchor="center")

        yscroll = ttk.Scrollbar(
            frame, orient="vertical", command=tree.yview
        )
        xscroll = ttk.Scrollbar(
            frame, orient="horizontal", command=tree.xview
        )

        tree.configure(
            yscrollcommand=yscroll.set,
            xscrollcommand=xscroll.set
        )

        tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")

        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        for index, row in enumerate(rows):
            tree.insert(
                "", "end",
                values=[row.get(col, "") for col in columns],
                tags=("evenrow" if index % 2 == 0 else "oddrow",)
            )
        tree.tag_configure("evenrow", background=WHITE)
        tree.tag_configure("oddrow", background="#F1F5F1")

        return tree

    # ---------------- ADMIN: USERS ----------------
    def users_page(self):
        self.page("Manage Users", "Approve NGOs and manage registered accounts")

        controls = tk.Frame(self.content, bg=BG)
        controls.pack(fill="x", pady=12)

        def change_status(status):
            selected = tree.selection()
            if not selected:
                messagebox.showwarning("Select", "Select a user first.")
                return

            uid = tree.item(selected[0], "values")[0]

            if int(uid) == self.user["id"]:
                messagebox.showwarning(
                    "Not Allowed", "You cannot change your own status."
                )
                return

            self.db.execute(
                "UPDATE users SET status=? WHERE id=?", (status, uid)
            )
            self.users_page()

        self.button(
            controls, "APPROVE / ACTIVATE",
            lambda: change_status("Active"), GREEN
        ).pack(side="right", padx=4)

        self.button(
            controls, "DEACTIVATE",
            lambda: change_status("Inactive"), RED
        ).pack(side="right", padx=4)

        rows = self.db.query("""
            SELECT id,name,username,role,phone,email,status
            FROM users ORDER BY id DESC
        """)

        tree = self.table(
            ("id", "name", "username", "role", "phone", "email", "status"),
            rows
        )
    # ---------------- ADMIN: DONATIONS ----------------
    def donations_page(self):
        self.page("All Donations", "Food donations submitted by donors")

        rows = self.db.query("""
            SELECT d.id,u.name AS donor,d.food_name,d.quantity,d.unit,
            COALESCE(d.remaining_quantity,d.quantity) AS remaining_quantity,
            d.food_type,d.expiry_date,d.pickup_address,d.status
            FROM donations d JOIN users u ON u.id=d.donor_id
            ORDER BY d.id DESC
        """)

        self.table(
            ("id", "donor", "food_name", "quantity", "unit",
             "remaining_quantity", "food_type", "expiry_date", "pickup_address", "status"),
            rows
        )

    # ---------------- ADMIN: REQUESTS ----------------
    def requests_page(self):
        self.page("Food Requests", "Food requirements submitted by NGOs")

        rows = self.db.query("""
            SELECT r.id,u.name AS ngo,r.food_name,r.quantity,r.unit,
            r.people,r.required_date,r.address,r.status
            FROM food_requests r JOIN users u ON u.id=r.ngo_id
            ORDER BY r.id DESC
        """)

        self.table(
            ("id", "ngo", "food_name", "quantity", "unit", "people",
             "required_date", "address", "status"),
            rows
        )

    # ---------------- DONOR: ADD DONATION ----------------
    def add_donation_page(self):
        self.page("Add Food Donation", "Enter food and pickup details")

        form = tk.Frame(self.content, bg=WHITE, padx=22, pady=12)
        form.pack(fill="both", expand=True)
        form.grid_columnconfigure(0, weight=1, uniform="donation")
        form.grid_columnconfigure(1, weight=1, uniform="donation")

        names = [
            "Food Name", "Quantity", "Unit", "Food Type",
            "Prepared Date", "Expiry Date", "Pickup Address", "Notes"
        ]

        fields = {}
        for index, name in enumerate(names):
            row, col = divmod(index, 2)
            cell = tk.Frame(form, bg=WHITE)
            cell.grid(row=row, column=col, sticky="ew", padx=8, pady=3)
            self.label(cell, name)
            fields[name] = self.entry(cell)

        fields["Unit"].insert(0, "kg")
        fields["Food Type"].insert(0, "Cooked")

        def save():
            try:
                quantity = float(fields["Quantity"].get())
                if quantity <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showwarning(
                    "Quantity", "Enter a valid quantity greater than zero."
                )
                return

            food = " ".join(fields["Food Name"].get().strip().split()).title()
            address = fields["Pickup Address"].get().strip()

            if not food or not address:
                messagebox.showwarning(
                    "Required", "Food name and pickup address are required."
                )
                return

            self.db.execute("""
                INSERT INTO donations
                (donor_id,food_name,quantity,unit,food_type,
                 prepared_date,expiry_date,pickup_address,notes,
                 status,created_at,remaining_quantity)
                VALUES(?,?,?,?,?,?,?,?,?,'Available',?,?)
            """, (
                self.user["id"], food, quantity,
                fields["Unit"].get().strip(),
                fields["Food Type"].get().strip(),
                fields["Prepared Date"].get().strip(),
                fields["Expiry Date"].get().strip(),
                address, fields["Notes"].get().strip(),
                self.db.now(), quantity
            ))

            messagebox.showinfo("Success", "Donation added successfully.")
            self.my_donations_page()

        self.button(form, "SUBMIT DONATION", save, GREEN).grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=(12, 2)
        )

    def my_donations_page(self):
        self.page("My Donations", "Your submitted donation records")

        rows = self.db.query("""
            SELECT id,food_name,quantity,unit,food_type,expiry_date,
            pickup_address,status,created_at
            FROM donations WHERE donor_id=? ORDER BY id DESC
        """, (self.user["id"],))

        self.table(
            ("id", "food_name", "quantity", "unit", "food_type",
             "expiry_date", "pickup_address", "status", "created_at"),
            rows
        )

    # ---------------- NGO: ADD REQUEST ----------------
    def add_request_page(self):
        self.page("Create Food Request", "Enter the food required by your NGO")

        form = tk.Frame(self.content, bg=WHITE, padx=22, pady=12)
        form.pack(fill="both", expand=True)
        form.grid_columnconfigure(0, weight=1, uniform="request")
        form.grid_columnconfigure(1, weight=1, uniform="request")

        names = [
            "Food Name", "Quantity", "Unit", "Number of People",
            "Required Date", "Delivery Address", "Notes"
        ]

        fields = {}
        for index, name in enumerate(names):
            row, col = divmod(index, 2)
            cell = tk.Frame(form, bg=WHITE)
            cell.grid(row=row, column=col, sticky="ew", padx=8, pady=3)
            self.label(cell, name)
            fields[name] = self.entry(cell)

        fields["Unit"].insert(0, "kg")
        fields["Number of People"].insert(0, "1")

        def save():
            try:
                quantity = float(fields["Quantity"].get())
                people = int(fields["Number of People"].get())
                if quantity <= 0 or people <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showwarning(
                    "Invalid Input",
                    "Quantity and number of people must be positive numbers."
                )
                return

            food = " ".join(fields["Food Name"].get().strip().split()).title()
            address = fields["Delivery Address"].get().strip()

            if not food or not address:
                messagebox.showwarning(
                    "Required", "Food name and delivery address are required."
                )
                return

            self.db.execute("""
                INSERT INTO food_requests
                (ngo_id,food_name,quantity,unit,people,required_date,
                 address,notes,status,created_at)
                VALUES(?,?,?,?,?,?,?,?,'Pending',?)
            """, (
                self.user["id"], food, quantity,
                fields["Unit"].get().strip(), people,
                fields["Required Date"].get().strip(),
                address, fields["Notes"].get().strip(),
                self.db.now()
            ))

            messagebox.showinfo("Success", "Food request submitted.")
            self.my_requests_page()

        self.button(form, "SUBMIT REQUEST", save, GREEN).grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=(12, 2)
        )

    def my_requests_page(self):
        self.page("My Food Requests", "Track your NGO food requests")

        rows = self.db.query("""
            SELECT id,food_name,quantity,unit,people,required_date,
            address,status,created_at
            FROM food_requests WHERE ngo_id=? ORDER BY id DESC
        """, (self.user["id"],))

        self.table(
            ("id", "food_name", "quantity", "unit", "people",
             "required_date", "address", "status", "created_at"),
            rows
        )

    def available_page(self):
        self.page("Available Donations", "Donations currently available")

        rows = self.db.query("""
            SELECT d.id,u.name AS donor,d.food_name,
            COALESCE(d.remaining_quantity,d.quantity) AS quantity,
            d.unit,d.food_type,d.expiry_date,d.pickup_address
            FROM donations d JOIN users u ON u.id=d.donor_id
            WHERE d.status='Available'
              AND COALESCE(d.remaining_quantity,d.quantity)>0
            ORDER BY d.id DESC
        """)

        self.table(
            ("id", "donor", "food_name", "quantity", "unit",
             "food_type", "expiry_date", "pickup_address"),
            rows
        )

    # ---------------- ADMIN: MATCHING ----------------
    def match_page(self):
        self.page(
            "Match Donations",
            "Select an NGO request. The system combines compatible donations "
            "from multiple donors until the request is fulfilled."
        )

        requests = self.db.query("""
            SELECT r.id, r.food_name, r.quantity, r.unit, r.status,
                   COALESCE((
                       SELECT SUM(m.quantity)
                       FROM donation_matches m
                       WHERE m.request_id=r.id
                   ), 0) AS fulfilled
            FROM food_requests r
            WHERE r.status IN ('Pending', 'Partially Matched')
            ORDER BY r.id
        """)

        form = tk.Frame(self.content, bg=WHITE, padx=22, pady=20)
        form.pack(fill="x")

        request_map = {
            f"#{r['id']} - {r['food_name']} | "
            f"{max(0, float(r['quantity']) - float(r['fulfilled'])):g} "
            f"{r['unit']} still needed": r["id"]
            for r in requests
        }

        self.label(form, "Select NGO Request")
        rbox = ttk.Combobox(
            form, values=list(request_map), state="readonly"
        )
        rbox.pack(fill="x", ipady=5)

        def match():
            if not rbox.get():
                messagebox.showwarning(
                    "Select Request", "Please select an NGO request."
                )
                return

            request_id = request_map[rbox.get()]
            try:
                allocations, still_needed = self.db.match_request(
                    request_id, self.user["id"]
                )
            except ValueError as error:
                messagebox.showerror("Matching", str(error))
                return

            if not allocations:
                messagebox.showinfo(
                    "No Matching Donations",
                    "No compatible available donations were found for this request."
                )
                self.match_page()
                return

            details = "\\n".join(
                f"Donation #{item['donation_id']}: {item['quantity']:g}"
                for item in allocations
            )
            if still_needed > 0:
                messagebox.showinfo(
                    "Partially Matched",
                    "Available donations have been allocated, but the request "
                    f"is still short by {still_needed:g}.\\n\\n{details}"
                )
            else:
                messagebox.showinfo(
                    "Request Fulfilled",
                    "The request has been fulfilled using these donations:\\n\\n"
                    + details
                )
            self.match_page()

        self.button(
            form, "MATCH AVAILABLE DONATIONS", match, GREEN
        ).pack(fill="x", pady=(18, 0))

        tk.Label(
            self.content,
            text="FoodBridge checks the food name and unit, then combines available "
                 "quantities from different donors. Any unfulfilled balance "
                 "remains pending until more matching food is available.",
            bg=BG, fg="#64748B", wraplength=850, justify="left"
        ).pack(anchor="w", pady=12)

        history = self.db.query("""
            SELECT m.id AS match_id, m.request_id, d.food_name,
                   u.name AS donor, m.quantity, d.unit, m.status
            FROM donation_matches m
            JOIN donations d ON d.id=m.donation_id
            JOIN users u ON u.id=d.donor_id
            ORDER BY m.id DESC
        """)
        if history:
            tk.Label(
                self.content, text="Matching Records",
                bg=BG, fg=NAVY, font=("Arial", 12, "bold")
            ).pack(anchor="w", pady=(10, 5))
            self.table(
                ("match_id", "request_id", "food_name", "donor",
                 "quantity", "unit", "status"),
                history
            )

    # ---------------- ADMIN: DISTRIBUTIONS ----------------
    def distribution_page(self):
        self.page(
            "Manage Distributions",
            "Select a distribution record, then assign an active volunteer."
        )

        # Keep the assignment controls ABOVE the table so they remain
        # visible even when the distribution list contains many records.
        controls = tk.Frame(self.content, bg=BG)
        controls.pack(fill="x", pady=(0, 10))

        rows = self.db.query("""
            SELECT x.id AS distribution_id,m.id AS match_id,
                   d.food_name,m.quantity,r.unit,
                   COALESCE(v.name, 'Not Assigned') AS volunteer,
                   x.status,x.remarks
            FROM distributions x
            JOIN donation_matches m ON m.id=x.match_id
            JOIN donations d ON d.id=m.donation_id
            JOIN food_requests r ON r.id=m.request_id
            LEFT JOIN users v ON v.id=x.volunteer_id
            ORDER BY x.id DESC
        """)

        def assign():
            selected = tree.selection()
            if not selected:
                messagebox.showwarning(
                    "Select Distribution",
                    "Please select a distribution row from the table first."
                )
                return

            selected_values = tree.item(selected[0], "values")
            dist_id = selected_values[0]
            current_status = selected_values[6]

            if current_status == "Delivered":
                messagebox.showinfo(
                    "Already Delivered",
                    "A volunteer cannot be reassigned after delivery is completed."
                )
                return

            volunteers = self.db.query("""
                SELECT id, name FROM users
                WHERE role='Volunteer' AND status='Active'
                ORDER BY name
            """)

            if not volunteers:
                messagebox.showinfo(
                    "No Active Volunteers",
                    "There are no active volunteer accounts. "
                    "Ask a volunteer to register, then try again."
                )
                return

            win = tk.Toplevel(self.root)
            win.title("Assign Volunteer")
            win.geometry("410x220")
            win.resizable(False, False)
            win.configure(bg=WHITE)
            win.transient(self.root)
            win.grab_set()

            mapping = {
                f"{volunteer['name']} (ID {volunteer['id']})": volunteer["id"]
                for volunteer in volunteers
            }

            tk.Label(
                win,
                text=f"Assign volunteer to Distribution #{dist_id}",
                bg=WHITE, fg=NAVY, font=("Arial", 11, "bold")
            ).pack(pady=(22, 12))

            combo = ttk.Combobox(
                win, values=list(mapping.keys()), state="readonly"
            )
            combo.pack(fill="x", padx=28, ipady=5)

            def confirm():
                selected_volunteer = combo.get()
                if not selected_volunteer:
                    messagebox.showwarning(
                        "Select Volunteer",
                        "Please choose a volunteer before assigning."
                    )
                    return

                self.db.execute("""
                    UPDATE distributions
                    SET volunteer_id=?, assigned_by=?, status='Assigned'
                    WHERE id=?
                """, (
                    mapping[selected_volunteer],
                    self.user["id"],
                    dist_id
                ))
                win.destroy()
                messagebox.showinfo(
                    "Assignment Successful",
                    "Volunteer has been assigned successfully."
                )
                self.distribution_page()

            self.button(
                win, "CONFIRM ASSIGNMENT", confirm, GREEN
            ).pack(fill="x", padx=28, pady=18)

        self.button(
            controls, "ASSIGN VOLUNTEER TO SELECTED ROW", assign, GREEN
        ).pack(side="left")

        self.button(
            controls, "REFRESH", self.distribution_page, NAVY
        ).pack(side="left", padx=8)

        if not rows:
            tk.Label(
                self.content,
                text="No distribution records are available yet. "
                     "Match an NGO food request first.",
                bg=BG, fg=TEXT, font=("Arial", 11)
            ).pack(anchor="w", pady=20)
            return

        tree = self.table(
            ("distribution_id", "match_id", "food_name", "quantity",
             "unit", "volunteer", "status", "remarks"),
            rows
        )
        tree.configure(height=10)

    # ---------------- VOLUNTEER ----------------
    def volunteer_page(self):
        self.page(
            "My Assignments",
            "View assigned deliveries and update their progress"
        )

        rows = self.db.query("""
            SELECT x.id AS distribution_id,m.id AS match_id,
            d.food_name,m.quantity,r.unit,r.address AS delivery_address,
            x.status,x.remarks
            FROM distributions x
            JOIN donation_matches m ON m.id=x.match_id
            JOIN donations d ON d.id=m.donation_id
            JOIN food_requests r ON r.id=m.request_id
            WHERE x.volunteer_id=?
            ORDER BY x.id DESC
        """, (self.user["id"],))

        tree = self.table(
            ("distribution_id", "match_id", "food_name", "quantity",
             "unit", "delivery_address", "status", "remarks"),
            rows
        )

        controls = tk.Frame(self.content, bg=BG)
        controls.pack(fill="x", pady=12)

        def update_status(status):
            selected = tree.selection()
            if not selected:
                messagebox.showwarning(
                    "Select", "Select an assignment first."
                )
                return

            dist_id = tree.item(selected[0], "values")[0]
            delivered_at = self.db.now() if status == "Delivered" else None

            self.db.execute("""
                UPDATE distributions
                SET status=?,delivered_at=COALESCE(?,delivered_at)
                WHERE id=? AND volunteer_id=?
            """, (
                status, delivered_at, dist_id, self.user["id"]
            ))

            self.volunteer_page()

        self.button(
            controls, "PICKED UP",
            lambda: update_status("Picked Up"), BLUE
        ).pack(side="right", padx=4)

        self.button(
            controls, "MARK DELIVERED",
            lambda: update_status("Delivered"), GREEN
        ).pack(side="right", padx=4)

    # ---------------- REPORTS ----------------
    def reports_page(self):
        self.page("Reports", "Summary of FoodBridge system activities")

        counts = self.db.counts()
        completed = self.db.one("""
            SELECT COUNT(*) n FROM distributions
            WHERE status='Delivered'
        """)["n"]

        box = tk.Frame(self.content, bg=WHITE, padx=25, pady=22)
        box.pack(fill="x")

        for title, value in counts.items():
            tk.Label(
                box, text=f"Total {title}:  {value}",
                bg=WHITE, fg=TEXT, font=("Arial", 12, "bold")
            ).pack(anchor="w", pady=8)

        tk.Label(
            box, text=f"Completed Distributions:  {completed}",
            bg=WHITE, fg=GREEN, font=("Arial", 12, "bold")
        ).pack(anchor="w", pady=8)

        tk.Label(
            self.content,
            text="Report values are calculated from the local SQLite database.",
            bg=BG, fg="#64748B"
        ).pack(anchor="w", pady=12)


# ---------------- RUN APPLICATION ----------------
if __name__ == "__main__":
    root = tk.Tk()
    app = FoodBridge(root)
    root.mainloop()
