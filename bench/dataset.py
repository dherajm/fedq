"""Ironleaf Hardware: a readable, TPC-H-derived dataset.

DuckDB's `dbgen` produces TPC-H, whose text columns are filler ("Customer#000000042",
"furiously regular deposits ..."). This module keeps everything that makes TPC-H a
useful benchmark — the keys, the join graph, row counts per scale factor, the value
distributions of quantities, prices, discounts and dates — and replaces the rest:

* tables and columns get plain names (lineitem -> order_items, l_extendedprice -> gross_amount);
* names, cities, e-mails, companies, brands and products are drawn from realistic pools,
  chosen deterministically from the row's key, so the same scale factor always gives the
  same data;
* codes become words ('1-URGENT' -> 'Urgent', 'SM BOX' -> 'Small box');
* all dates move forward 28 years (1992-1998 -> 2020-2026; 28 keeps leap days intact).

The story: Ironleaf Hardware is a wholesaler of door, cabinet and plumbing hardware.
Customers and suppliers live in its CRM (PostgreSQL), orders in its web shop (MongoDB),
the product catalogue is a CSV export, and supplier price lists arrive as XML.
"""

from __future__ import annotations

import duckdb

DATE_SHIFT_YEARS = 28

# --- people and places, per TPC-H nation (keys 0..24 in TPC-H order) -------------------------------
# (country, first names, last names, cities, company suffix)
COUNTRIES = [
    ("Algeria", "Amine Yasmine Karim Lina Sofiane Meriem Walid Sara Nabil Imane",
     "Benali Haddad Bouzid Mansouri Saidi Belkacem Khelifi Rahmani Cherif Larbi",
     "Algiers|Oran|Constantine|Annaba", "SARL"),
    ("Argentina", "Mateo Valentina Santiago Camila Lucas Martina Joaquin Sofia Tomas Lucia",
     "Gonzalez Rodriguez Fernandez Lopez Martinez Garcia Perez Romero Sosa Alvarez",
     "Buenos Aires|Cordoba|Rosario|Mendoza", "S.A."),
    ("Brazil", "Gabriel Ana Pedro Beatriz Rafael Julia Felipe Larissa Bruno Mariana",
     "Silva Santos Oliveira Souza Costa Pereira Almeida Carvalho Ribeiro Lima",
     "Sao Paulo|Rio de Janeiro|Belo Horizonte|Curitiba", "Ltda."),
    ("Canada", "Liam Emma Noah Olivia Ethan Chloe Owen Ava Jacob Maya",
     "Tremblay Smith Roy Gagnon Brown Wilson MacDonald Taylor Campbell Leblanc",
     "Toronto|Montreal|Vancouver|Calgary", "Inc."),
    ("Egypt", "Omar Nour Ahmed Mariam Youssef Salma Mostafa Hana Karim Farida",
     "Hassan Mahmoud Ibrahim Ali Mostafa Abdelrahman Saleh Fawzy Kamel Nasser",
     "Cairo|Alexandria|Giza|Port Said", "S.A.E."),
    ("Ethiopia", "Abebe Hana Dawit Selam Yonas Meron Bereket Tigist Samuel Liya",
     "Tesfaye Bekele Girma Haile Alemu Mekonnen Tadesse Kebede Wolde Negash",
     "Addis Ababa|Dire Dawa|Bahir Dar|Hawassa", "PLC"),
    ("France", "Louis Camille Hugo Lea Jules Manon Arthur Chloe Paul Ines",
     "Martin Bernard Dubois Thomas Robert Richard Petit Durand Leroy Moreau",
     "Paris|Lyon|Marseille|Toulouse", "SARL"),
    ("Germany", "Leon Mia Felix Hannah Jonas Lena Paul Emilia Lukas Clara",
     "Muller Schmidt Schneider Fischer Weber Meyer Wagner Becker Hoffmann Koch",
     "Berlin|Munich|Hamburg|Stuttgart", "GmbH"),
    ("India", "Ravi Priya Arjun Ananya Vikram Meera Rahul Kavya Aditya Divya",
     "Sharma Iyer Patel Reddy Nair Gupta Rao Menon Singh Kulkarni",
     "Bengaluru|Mumbai|Chennai|Delhi|Hyderabad|Pune", "Pvt Ltd"),
    ("Indonesia", "Budi Siti Agus Dewi Rizky Putri Andi Ayu Fajar Indah",
     "Santoso Wijaya Pratama Saputra Hidayat Kusuma Nugroho Setiawan Halim Gunawan",
     "Jakarta|Surabaya|Bandung|Medan", "PT"),
    ("Iran", "Ali Zahra Reza Fatemeh Amir Maryam Hossein Sara Mehdi Niloufar",
     "Hosseini Ahmadi Karimi Rezaei Moradi Jafari Rahimi Mohammadi Kazemi Sadeghi",
     "Tehran|Isfahan|Shiraz|Tabriz", "Co."),
    ("Iraq", "Mustafa Zainab Hassan Noor Ahmed Fatima Ali Rusul Hussein Maryam",
     "Al-Jaburi Al-Saadi Al-Tamimi Al-Obaidi Al-Rubaie Al-Dulaimi Kadhim Jassim Abbas Salman",
     "Baghdad|Basra|Erbil|Mosul", "Co."),
    ("Japan", "Haruto Yui Sota Hina Ren Aoi Yuto Sakura Riku Mei",
     "Sato Suzuki Takahashi Tanaka Watanabe Ito Yamamoto Nakamura Kobayashi Kato",
     "Tokyo|Osaka|Nagoya|Yokohama", "Co., Ltd."),
    ("Jordan", "Zaid Lana Omar Dana Khaled Rania Faris Tala Yazan Leen",
     "Haddad Khoury Nasser Masri Qasem Zoubi Hijazi Saleh Odeh Amin",
     "Amman|Irbid|Zarqa|Aqaba", "LLC"),
    ("Kenya", "Brian Faith Kevin Mercy Dennis Grace Collins Joy Victor Esther",
     "Otieno Wanjiru Kamau Mwangi Ochieng Njeri Kiprop Achieng Mutua Wambui",
     "Nairobi|Mombasa|Kisumu|Nakuru", "Ltd"),
    ("Morocco", "Youssef Salma Mehdi Kenza Hamza Imane Anas Zineb Ayoub Hiba",
     "Alaoui Bennani Idrissi Tazi Elfassi Berrada Chraibi Lahlou Benjelloun Amrani",
     "Casablanca|Rabat|Marrakesh|Tangier", "SARL"),
    ("Mozambique", "Joao Ana Carlos Maria Paulo Rosa Antonio Luisa Manuel Ines",
     "Machel Mondlane Cossa Sitoe Tembe Nhantumbo Macuacua Mabunda Chissano Langa",
     "Maputo|Beira|Nampula|Matola", "Lda."),
    ("Peru", "Diego Valeria Sebastian Camila Alonso Daniela Gonzalo Fernanda Renzo Andrea",
     "Quispe Flores Rojas Vargas Mendoza Huaman Torres Chavez Ramos Castillo",
     "Lima|Arequipa|Cusco|Trujillo", "S.A.C."),
    ("China", "Wei Fang Jun Li Hao Mei Lei Xin Yang Ying",
     "Wang Li Zhang Liu Chen Yang Huang Zhao Wu Zhou",
     "Shanghai|Beijing|Shenzhen|Guangzhou|Hangzhou", "Co., Ltd."),
    ("Romania", "Andrei Ioana Mihai Elena Alexandru Maria Stefan Ana Bogdan Diana",
     "Popescu Ionescu Popa Dumitru Stan Stoica Gheorghe Rusu Munteanu Matei",
     "Bucharest|Cluj-Napoca|Timisoara|Iasi", "SRL"),
    ("Saudi Arabia", "Abdullah Noura Faisal Reem Turki Lama Khalid Sara Saud Haya",
     "Al-Otaibi Al-Qahtani Al-Ghamdi Al-Harbi Al-Zahrani Al-Shehri Al-Dosari Al-Mutairi Al-Anazi Al-Subaie",
     "Riyadh|Jeddah|Dammam|Mecca", "Co."),
    ("Vietnam", "Minh Linh Huy Trang Nam Thao Duc Mai Quang Hoa",
     "Nguyen Tran Le Pham Hoang Phan Vu Dang Bui Do",
     "Ho Chi Minh City|Hanoi|Da Nang|Hai Phong", "JSC"),
    ("Russia", "Alexei Anna Dmitri Maria Ivan Olga Sergei Elena Nikolai Tatiana",
     "Ivanov Smirnov Kuznetsov Popov Volkov Sokolov Lebedev Kozlov Novikov Morozov",
     "Moscow|Saint Petersburg|Novosibirsk|Kazan", "LLC"),
    ("United Kingdom", "Oliver Amelia George Isla Harry Ava Jack Emily Charlie Sophie",
     "Smith Jones Williams Taylor Brown Davies Evans Wilson Thomas Roberts",
     "London|Manchester|Birmingham|Edinburgh", "Ltd"),
    ("United States", "James Olivia Michael Emma William Sophia Daniel Isabella Ethan Mia",
     "Johnson Miller Davis Garcia Anderson Thompson Moore Clark Lewis Walker",
     "New York|Chicago|Houston|San Francisco|Seattle", "Inc."),
]

SUPPLIER_WORDS = ["Metal Works", "Hardware", "Fittings", "Industries", "Components", "Brassware",
                  "Castings", "Trading", "Manufacturing", "Forge"]

# --- products -----------------------------------------------------------------------------------
ITEMS = [  # (item, category)
    ("Door Handle", "Door hardware"), ("Door Hinge", "Door hardware"), ("Door Knob", "Door hardware"),
    ("Deadbolt Lock", "Door hardware"), ("Door Stop", "Door hardware"),
    ("Drawer Pull", "Cabinet hardware"), ("Cabinet Knob", "Cabinet hardware"),
    ("Cabinet Hinge", "Cabinet hardware"), ("Drawer Slide", "Cabinet hardware"),
    ("Kitchen Faucet", "Plumbing"), ("Ball Valve", "Plumbing"), ("Pipe Elbow", "Plumbing"),
    ("Pipe Coupling", "Plumbing"), ("Shower Head", "Plumbing"),
    ("Hex Bolt Set", "Fasteners"), ("Wood Screw Box", "Fasteners"), ("Anchor Bolt", "Fasteners"),
    ("Washer Set", "Fasteners"),
    ("Coat Hook", "Fixtures"), ("Shelf Bracket", "Fixtures"), ("Towel Rail", "Fixtures"),
    ("Curtain Rod", "Fixtures"),
]
COLORS = ["Black", "White", "Silver", "Gold", "Bronze", "Chrome", "Graphite", "Ivory",
          "Green", "Blue", "Red", "Grey", "Copper", "Champagne", "Gunmetal", "Rose Gold"]
MANUFACTURERS = ["Ironleaf Works", "Northgate Metals", "Solano Industries", "Kestrel Manufacturing",
                 "Bayview Foundry"]
BRANDS = [  # Brand#MN -> BRANDS[(M-1)*5 + (N-1)], grouped by manufacturer M
    "Ironleaf", "Ironleaf Pro", "Leafline", "Oakhold", "Fernwood",
    "Northgate", "Polaris", "Glacier", "Aurora", "Tundra",
    "Solano", "Casa Fina", "Terracotta", "Mesa", "Sierra",
    "Kestrel", "Falcon", "Merlin", "Osprey", "Harrier",
    "Bayview", "Harbor", "Tidewater", "Anchor & Co", "Seabright",
]
PACK_SIZE = {"SM": "Small", "MED": "Medium", "LG": "Large", "JUMBO": "Jumbo", "WRAP": "Wrap"}
PACK_KIND = {"CASE": "case", "BOX": "box", "BAG": "bag", "JAR": "jar", "PKG": "packet", "PACK": "pack",
             "CAN": "can", "DRUM": "drum"}

# --- order codes --------------------------------------------------------------------------------
ORDER_STATUS = {"F": "Delivered", "O": "Open", "P": "Partly shipped"}
PRIORITY = {"1-URGENT": "Urgent", "2-HIGH": "High", "3-MEDIUM": "Medium", "4-NOT SPECIFIED": "Normal",
            "5-LOW": "Low"}
RETURN_STATUS = {"R": "Returned", "A": "Kept", "N": "Pending"}
LINE_STATUS = {"F": "Shipped", "O": "Open"}
SHIP_MODE = {"AIR": "Air", "REG AIR": "Regular air", "MAIL": "Mail", "RAIL": "Rail", "SHIP": "Ship",
             "TRUCK": "Truck", "FOB": "Freight on board"}
SHIP_INSTRUCT = {"DELIVER IN PERSON": "Deliver in person", "COLLECT COD": "Cash on delivery",
                 "NONE": "None", "TAKE BACK RETURN": "Take back return"}
SEGMENT = {"AUTOMOBILE": "Automotive", "BUILDING": "Construction", "FURNITURE": "Furniture",
           "HOUSEHOLD": "Household", "MACHINERY": "Machinery"}

REP_FIRST = ["Asha", "Ben", "Carla", "Dev", "Elena", "Farid", "Grace", "Hiro", "Isabel", "Jonah", "Kofi", "Lara", "Marco", "Nina", "Omar", "Pia"]
REP_LAST = ["Okafor", "Lindqvist", "Moreau", "Chandra", "Novak", "Reyes", "Takeda", "Brennan", "Haddad", "Kowalski", "Silva", "Osei"]

# Tables in the final dataset and where they live.
PG_TABLES = ["regions", "countries", "customers", "suppliers"]
MONGO_TABLES = ["orders", "order_items"]
CSV_TABLES = ["products"]
XML_TABLES = ["product_suppliers"]
ALL_TABLES = PG_TABLES + MONGO_TABLES + CSV_TABLES + XML_TABLES

PRIMARY_KEYS = {
    "regions": ["region_id"], "countries": ["country_id"], "customers": ["customer_id"],
    "suppliers": ["supplier_id"],
}
MONGO_INDEXES = {
    "orders": [["order_id"], ["customer_id"], ["order_date"]],
    "order_items": [["order_id"], ["product_id"], ["supplier_id"], ["ship_date"]],
}


def _pick(pool_table: str, key_expr: str, salt: int) -> str:
    """Deterministic choice from a lookup table (i, v) using a multiplicative hash of a key."""
    return (f"(SELECT v FROM {pool_table} WHERE i = (({key_expr}) * 2654435761 + {salt}) "
            f"% (SELECT count(*) FROM {pool_table}))")


def build(duck: duckdb.DuckDBPyConnection, sf: float, skew: float = 0.0) -> None:
    """Generate TPC-H at `sf` into a scratch schema and create the Ironleaf tables in `main`.
    skew > 0 applies a power-law skew of exponent `skew` to who orders and what is ordered."""
    duck.execute("INSTALL tpch; LOAD tpch;")
    duck.execute("CREATE SCHEMA IF NOT EXISTS raw")
    duck.execute(f"CALL dbgen(sf={sf}, schema='raw')")

    # lookup tables
    def table(name: str, cols: str, rows: list[tuple]):
        duck.execute(f"CREATE OR REPLACE TEMP TABLE {name} ({cols})")
        duck.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})", rows)

    table("country_pool", "nk INTEGER, country VARCHAR, suffix VARCHAR",
          [(i, c[0], c[4]) for i, c in enumerate(COUNTRIES)])
    table("first_pool", "nk INTEGER, i INTEGER, v VARCHAR",
          [(n, i, w) for n, c in enumerate(COUNTRIES) for i, w in enumerate(c[1].split())])
    table("last_pool", "nk INTEGER, i INTEGER, v VARCHAR",
          [(n, i, w) for n, c in enumerate(COUNTRIES) for i, w in enumerate(c[2].split())])
    table("city_pool", "nk INTEGER, i INTEGER, v VARCHAR",
          [(n, i, w) for n, c in enumerate(COUNTRIES) for i, w in enumerate(c[3].split("|"))])
    table("supword_pool", "i INTEGER, v VARCHAR", list(enumerate(SUPPLIER_WORDS)))
    table("item_pool", "i INTEGER, v VARCHAR, category VARCHAR", [(i, a, b) for i, (a, b) in enumerate(ITEMS)])
    table("color_pool", "i INTEGER, v VARCHAR", list(enumerate(COLORS)))
    table("brand_pool", "code VARCHAR, brand VARCHAR, manufacturer VARCHAR",
          [(f"Brand#{m}{n}", BRANDS[(m - 1) * 5 + (n - 1)], MANUFACTURERS[m - 1])
           for m in range(1, 6) for n in range(1, 6)])
    for name, mapping in [("status_map", ORDER_STATUS), ("prio_map", PRIORITY), ("ret_map", RETURN_STATUS),
                          ("line_map", LINE_STATUS), ("mode_map", SHIP_MODE), ("instr_map", SHIP_INSTRUCT),
                          ("seg_map", SEGMENT), ("pack_size", PACK_SIZE), ("pack_kind", PACK_KIND)]:
        table(name, "k VARCHAR, v VARCHAR", list(mapping.items()))
    table("rep_first", "i INTEGER, v VARCHAR", list(enumerate(REP_FIRST)))
    table("rep_last", "i INTEGER, v VARCHAR", list(enumerate(REP_LAST)))

    def per_country(pool: str, key: str, nk: str, salt: int) -> str:
        return (f"(SELECT v FROM {pool} p WHERE p.nk = {nk} AND p.i = (({key}) * 2654435761 + {salt}) "
                f"% (SELECT count(*) FROM {pool} q WHERE q.nk = {nk}))")

    def shift(col: str) -> str:
        return f"CAST({col} + INTERVAL {DATE_SHIFT_YEARS} YEAR AS DATE)"

    def title(col: str) -> str:
        return (f"array_to_string(list_transform(string_split(lower({col}), ' '), "
                f"lambda w: upper(w[1]) || w[2:]), ' ')")

    duck.execute(f"""CREATE OR REPLACE TABLE regions AS
        SELECT r_regionkey AS region_id, {title('r_name')} AS name FROM raw.region ORDER BY 1""")
    duck.execute("""CREATE OR REPLACE TABLE countries AS
        SELECT n_nationkey AS country_id, cp.country AS name, n_regionkey AS region_id
        FROM raw.nation JOIN country_pool cp ON cp.nk = n_nationkey ORDER BY 1""")

    first = per_country("first_pool", "c_custkey", "c_nationkey", 7)
    last = per_country("last_pool", "c_custkey * 31", "c_nationkey", 3)
    city = per_country("city_pool", "c_custkey * 17", "c_nationkey", 11)
    duck.execute(f"""CREATE OR REPLACE TABLE customers AS
        WITH c AS (SELECT *, {first} AS fn, {last} AS ln, {city} AS city FROM raw.customer)
        SELECT c_custkey AS customer_id, fn || ' ' || ln AS name,
               lower(replace(fn || '.' || ln, ' ', '')) || c_custkey || '@example.com' AS email,
               c_phone AS phone, city, c_nationkey AS country_id,
               (SELECT v FROM seg_map WHERE k = c_mktsegment) AS segment,
               CAST(c_acctbal AS DOUBLE) AS account_balance
        FROM c ORDER BY 1""")

    s_last = per_country("last_pool", "s_suppkey * 13", "s_nationkey", 5)
    s_city = per_country("city_pool", "s_suppkey * 7", "s_nationkey", 2)
    duck.execute(f"""CREATE OR REPLACE TABLE suppliers AS
        SELECT s_suppkey AS supplier_id,
               {s_last} || ' ' || {_pick('supword_pool', 's_suppkey', 17)} || ' '
                 || (SELECT suffix FROM country_pool WHERE nk = s_nationkey) AS name,
               {s_city} AS city, s_nationkey AS country_id, s_phone AS phone,
               CAST(s_acctbal AS DOUBLE) AS account_balance
        FROM raw.supplier ORDER BY 1""")

    duck.execute(f"""CREATE OR REPLACE TABLE products AS
        WITH p AS (
          SELECT p.*, b.brand, b.manufacturer,
                 {_pick('item_pool', 'p_partkey', 1)} AS item,
                 (SELECT category FROM item_pool WHERE i = (p_partkey * 2654435761 + 1)
                    % (SELECT count(*) FROM item_pool)) AS category,
                 string_split(p_type, ' ') AS ty, string_split(p_container, ' ') AS co
          FROM raw.part p JOIN brand_pool b ON b.code = p.p_brand)
        SELECT p_partkey AS product_id,
               brand || ' ' || {title('ty[2]')} || ' ' || {title('ty[3]')} || ' ' || item AS name,
               category, brand, manufacturer,
               {title('ty[1]')} AS product_line, {title('ty[2]')} AS finish, {title('ty[3]')} AS material,
               {_pick('color_pool', 'p_partkey * 7', 5)} AS color,
               p_size * 10 AS size_mm,
               (SELECT v FROM pack_size WHERE k = co[1]) || ' ' || (SELECT v FROM pack_kind WHERE k = co[2])
                 AS packaging,
               CAST(p_retailprice AS DOUBLE) AS list_price
        FROM p ORDER BY 1""")

    duck.execute("""CREATE OR REPLACE TABLE product_suppliers AS
        SELECT ps_partkey AS product_id, ps_suppkey AS supplier_id, ps_availqty AS stock_qty,
               CAST(ps_supplycost AS DOUBLE) AS unit_cost
        FROM raw.partsupp ORDER BY 1, 2""")

    duck.execute(f"""CREATE OR REPLACE TABLE orders AS
        SELECT o_orderkey AS order_id, o_custkey AS customer_id, {shift('o_orderdate')} AS order_date,
               (SELECT v FROM status_map WHERE k = o_orderstatus) AS status,
               (SELECT v FROM prio_map WHERE k = o_orderpriority) AS priority,
               CAST(o_totalprice AS DOUBLE) AS total_price,
               {_pick('rep_first', "CAST(substr(o_clerk, 7) AS INTEGER)", 3)} || ' '
                 || {_pick('rep_last', "CAST(substr(o_clerk, 7) AS INTEGER) * 7", 1)} AS sales_rep
        FROM raw.orders ORDER BY 1""")

    duck.execute(f"""CREATE OR REPLACE TABLE order_items AS
        SELECT l_orderkey AS order_id, l_linenumber AS line_no, l_partkey AS product_id,
               l_suppkey AS supplier_id, CAST(l_quantity AS INTEGER) AS quantity,
               CAST(l_extendedprice AS DOUBLE) AS gross_amount, CAST(l_discount AS DOUBLE) AS discount,
               CAST(l_tax AS DOUBLE) AS tax,
               (SELECT v FROM ret_map WHERE k = l_returnflag) AS return_status,
               (SELECT v FROM line_map WHERE k = l_linestatus) AS line_status,
               {shift('l_shipdate')} AS ship_date, {shift('l_commitdate')} AS commit_date,
               {shift('l_receiptdate')} AS receipt_date,
               (SELECT v FROM mode_map WHERE k = l_shipmode) AS ship_mode,
               (SELECT v FROM instr_map WHERE k = l_shipinstruct) AS ship_instructions
        FROM raw.lineitem ORDER BY 1, 2""")

    duck.execute("DROP SCHEMA raw CASCADE")
    if skew:
        apply_skew(duck, skew)


def _unit(expr: str, salt: int) -> str:
    """Deterministic pseudo-uniform value in [0, 1) from an integer expression."""
    return f"((({expr}) * 2654435761 + {salt}) % 1000003) / 1000003.0"


def apply_skew(duck: duckdb.DuckDBPyConnection, a: float) -> None:
    """Power-law skew: id = 1 + floor(N * u^a) for u uniform in [0, 1). a = 1 is uniform; larger a
    concentrates rows on low ids (a = 3: the top 1 % of ids receive ~21 % of rows). TPC-H data is
    uniform, so this variant tests histograms, MCV lists and hash-join behaviour on hot keys.
    Each line's supplier is re-picked among the product's own suppliers (keeps the Q9 join valid)
    and gross_amount is recomputed from the new product's list price."""
    n_cust = duck.execute("SELECT max(customer_id) FROM customers").fetchone()[0]
    n_prod = duck.execute("SELECT max(product_id) FROM products").fetchone()[0]
    duck.execute(f"""CREATE OR REPLACE TABLE orders AS
        SELECT * REPLACE (CAST(1 + floor({n_cust} * pow({_unit('order_id', 12345)}, {a})) AS BIGINT) AS customer_id)
        FROM orders ORDER BY order_id""")
    duck.execute(f"""CREATE OR REPLACE TABLE order_items AS
        WITH picked AS (
          SELECT i.*, CAST(1 + floor({n_prod} * pow({_unit('i.order_id * 8 + i.line_no', 777)}, {a})) AS BIGINT) AS new_pid
          FROM order_items i),
        ranked AS (
          SELECT product_id, supplier_id, row_number() OVER (PARTITION BY product_id ORDER BY supplier_id) - 1 AS rn,
                 count(*) OVER (PARTITION BY product_id) AS n
          FROM product_suppliers)
        SELECT p.order_id, p.line_no, p.new_pid AS product_id, r.supplier_id, p.quantity,
               CAST(round(p.quantity * pr.list_price, 2) AS DOUBLE) AS gross_amount,
               p.discount, p.tax, p.return_status, p.line_status, p.ship_date, p.commit_date, p.receipt_date,
               p.ship_mode, p.ship_instructions
        FROM picked p
        JOIN products pr ON pr.product_id = p.new_pid
        JOIN ranked r ON r.product_id = p.new_pid AND r.rn = (p.order_id + p.line_no) % r.n
        ORDER BY p.order_id, p.line_no""")
