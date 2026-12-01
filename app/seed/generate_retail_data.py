"""Generate a local SQLite retail database (deterministic).

Layers:
  raw_*   : operational source tables (some messy on purpose: test orders, cancelled orders, pending refunds)
  dim_*   : conformed dimensions
  gold_*  : sales / refunds / orders marts
  fact_*  : inventory + ad spend facts

Story: a US specialty retailer's Thanksgiving 2026 campaign (orders 2026-11-19 .. 2026-12-13).
Run:  python -m app.seed.generate_retail_data
"""
import math
import random
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta

from app.config import RETAIL_DB

SEED = 2026
START, END = date(2026, 11, 19), date(2026, 12, 13)
DATA_ASOF = datetime(2026, 12, 14, 9, 0, 0)   # data is loaded up to here
THANKSGIVING, BLACK_FRIDAY, CYBER_MONDAY = date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30)

FIRST = "James Mary Robert Patricia John Jennifer Michael Linda David Elizabeth William Barbara Richard Susan Joseph Jessica Thomas Sarah Charles Karen Chris Nancy Daniel Lisa Matthew Betty Anthony Sandra Mark Ashley Donald Kim Steven Emily Paul Donna Andrew Michelle Joshua Carol Kenneth Amanda Kevin Melissa Brian Deborah George Stephanie Edward Rebecca Ronald Laura Timothy Sharon Jason Cynthia Jeffrey Kathleen Ryan Amy Jacob Angela Gary Shirley Nicholas Anna Eric Brenda Jonathan Pamela Stephen Emma Larry Nicole Justin Helen Scott Samantha Brandon Katherine Benjamin Christine Samuel Debra Gregory Rachel Alexander Carolyn Patrick Janet Frank Maria Raymond Catherine Jack Heather Dennis Diane Jerry Olivia Tyler Julie Aaron Joyce Jose Victoria Adam Ruth Nathan Virginia Henry Lauren Zachary Kelly Douglas Christina Peter Joan Kyle Evelyn Noah Judith".split()
LAST = "Smith Johnson Williams Brown Jones Garcia Miller Davis Rodriguez Martinez Hernandez Lopez Gonzalez Wilson Anderson Thomas Taylor Moore Jackson Martin Lee Perez Thompson White Harris Sanchez Clark Ramirez Lewis Robinson Walker Young Allen King Wright Scott Torres Nguyen Hill Flores Green Adams Nelson Baker Hall Rivera Campbell Mitchell Carter Roberts Gomez Phillips Evans Turner Diaz Parker Cruz Edwards Collins Reyes Stewart Morris Morales Murphy Cook Rogers Gutierrez Ortiz Morgan Cooper Peterson Bailey Reed Kelly Howard Ramos Kim Cox Ward Richardson Watson Brooks Chavez Wood James Bennett Gray Mendoza Ruiz Hughes Price Alvarez Castillo Sanders Patel Myers Long Ross Foster Jimenez".split()
STATES = {  # state -> (region, cities)
    "NY": ("Northeast", ["New York", "Buffalo", "Albany"]), "MA": ("Northeast", ["Boston", "Worcester"]),
    "PA": ("Northeast", ["Philadelphia", "Pittsburgh"]), "NJ": ("Northeast", ["Newark", "Jersey City"]),
    "GA": ("Southeast", ["Atlanta", "Savannah"]), "FL": ("Southeast", ["Miami", "Orlando", "Tampa"]),
    "NC": ("Southeast", ["Charlotte", "Raleigh"]), "TN": ("Southeast", ["Nashville", "Memphis"]),
    "IL": ("Midwest", ["Chicago", "Naperville"]), "OH": ("Midwest", ["Columbus", "Cleveland"]),
    "MI": ("Midwest", ["Detroit", "Ann Arbor"]), "MN": ("Midwest", ["Minneapolis", "St. Paul"]),
    "TX": ("Southwest", ["Houston", "Dallas", "Austin"]), "AZ": ("Southwest", ["Phoenix", "Tucson"]),
    "CO": ("West", ["Denver", "Boulder"]), "CA": ("West", ["Los Angeles", "San Diego", "San Jose"]),
    "WA": ("West", ["Seattle", "Tacoma"]), "OR": ("West", ["Portland", "Eugene"]),
}
STATE_WEIGHT = {"CA": 10, "TX": 9, "NY": 9, "FL": 8, "IL": 6, "PA": 5, "OH": 4, "GA": 5, "NC": 4, "MI": 3, "NJ": 4, "WA": 4, "MA": 4, "AZ": 3, "CO": 3, "TN": 2, "MN": 2, "OR": 2}

CATALOG = {  # category -> {subcategory: (price_lo, price_hi, margin)}
    "Electronics": {"Televisions": (299, 1499, .18), "Headphones": (39, 349, .35), "Laptops": (449, 1899, .14), "Tablets": (129, 899, .17), "Smart Home": (29, 249, .38), "Gaming": (39, 599, .22), "Cameras": (149, 1199, .20)},
    "Apparel": {"Jackets": (59, 299, .55), "Sweaters": (29, 129, .58), "Jeans": (39, 119, .56), "Boots": (59, 249, .52), "Activewear": (24, 109, .57), "Accessories": (12, 79, .62)},
    "Home & Kitchen": {"Cookware": (24, 249, .45), "Small Appliances": (29, 299, .38), "Bedding": (29, 189, .50), "Decor": (14, 119, .55), "Storage": (12, 89, .48)},
    "Toys": {"Building Sets": (14, 149, .40), "Dolls & Plush": (12, 89, .45), "Board Games": (14, 59, .42), "Outdoor Play": (24, 199, .40)},
    "Beauty": {"Skincare": (12, 99, .60), "Fragrance": (29, 169, .62), "Makeup": (9, 59, .60), "Gift Sets": (19, 129, .55)},
    "Sports & Outdoors": {"Fitness": (19, 349, .38), "Camping": (24, 299, .40), "Cycling": (29, 499, .30)},
    "Grocery & Gourmet": {"Baking": (4, 29, .30), "Candy & Snacks": (3, 24, .32), "Beverages": (5, 39, .28), "Gift Baskets": (24, 99, .42)},
}
BRANDS = {"Electronics": "Voltix Nordwave Pixelon Aurelia Zentro Lumio Kestrel".split(), "Apparel": "Northfield Harbor&Co Alder Wren Brightwater Cobalt".split(),
          "Home & Kitchen": "Hearthstone Kitchenly Casaverde Oakmere Simmer&Co Everhome".split(), "Toys": "Bricklark Pipsqueak Funtopia Meadowplay Gigglewood".split(),
          "Beauty": "Lumière Dewdrop Velvetine Aurora&Rose Glowlab".split(), "Sports & Outdoors": "Summit Ridge Stridely Trailforge Cadence Peakline".split(),
          "Grocery & Gourmet": "Harvest&Hearth Maple Lane Sweet Orchard Blue Barn Copper Kettle".split()}
ADJ = "Classic Premium Essential Pro Ultra Everyday Signature Deluxe Compact Heritage Smart Studio Cozy Alpine Elite".split()
RETURN_RATE = {"Electronics": .10, "Apparel": .19, "Home & Kitchen": .07, "Toys": .06, "Beauty": .05, "Sports & Outdoors": .08, "Grocery & Gourmet": .012}
REASONS = {
    "Apparel": [("WRONG_SIZE", .46), ("BUYERS_REMORSE", .26), ("DEFECTIVE_ITEM", .10), ("NOT_AS_DESCRIBED", .13), ("GIFT_RETURN", .05)],
    "Electronics": [("DEFECTIVE_ITEM", .38), ("BUYERS_REMORSE", .32), ("NOT_AS_DESCRIBED", .17), ("GIFT_RETURN", .08), ("LATE_DELIVERY", .05)],
}
DEFAULT_REASONS = [("BUYERS_REMORSE", .38), ("DEFECTIVE_ITEM", .22), ("NOT_AS_DESCRIBED", .18), ("GIFT_RETURN", .14), ("LATE_DELIVERY", .08)]
AD_CHANNELS = {"Paid Search": 4.2, "Paid Social": 2.9, "Email": 14.0, "Affiliate": 5.5, "Display": 1.8, "Influencer": 2.4}
UTM_WEIGHTS = [("Direct", .22), ("Organic Search", .18), ("Paid Search", .18), ("Paid Social", .12), ("Email", .14), ("Affiliate", .06), ("Display", .06), ("Influencer", .04)]


def wchoice(rng, pairs):
    r, acc = rng.random() * sum(w for _, w in pairs), 0.0
    for v, w in pairs:
        acc += w
        if r <= acc:
            return v
    return pairs[-1][0]


def daily_orders(d: date) -> int:
    if d == THANKSGIVING: return 70
    if d == BLACK_FRIDAY: return 640
    if d == date(2026, 11, 28): return 330
    if d == date(2026, 11, 29): return 260
    if d == CYBER_MONDAY: return 380
    if d == date(2026, 11, 25): return 190
    if d < THANKSGIVING: return {0: 125, 1: 130, 2: 190, 3: 110, 4: 115, 5: 150, 6: 140}[d.weekday()]
    base = 135 + (d - date(2026, 12, 1)).days * 3
    return int(base * (1.3 if d.weekday() >= 5 else 1.0))


def build_raw(con: sqlite3.Connection, rng: random.Random):
    c = con.cursor()
    # ---------- stores ----------
    formats = ["Mall", "Standalone", "Outlet", "Strip Center"]
    stores, store_w = [], {}
    sid = 0
    for st, w in sorted(STATE_WEIGHT.items(), key=lambda x: -x[1]):
        for _ in range(2 if w >= 5 else 1):
            sid += 1
            region, cities = STATES[st]
            city = rng.choice(cities)
            fmt = rng.choice(formats)
            sname = f"{city} {rng.choice(['Galleria', 'Center', 'Commons', 'Crossing', 'Plaza', 'Square'])}"
            if any(x[1] == sname for x in stores):   # keep store names unique (no extra rng draws, so data stays identical)
                sname += f" {['II', 'III', 'IV'][sum(x[1].startswith(sname) for x in stores) - 1]}"
            stores.append((f"S-{sid:03d}", sname, region, st, city, fmt,
                           (date(2012, 1, 1) + timedelta(days=rng.randint(0, 4400))).isoformat(), rng.randint(9000, 42000)))
            store_w[f"S-{sid:03d}"] = w * rng.uniform(.7, 1.4) * (1.3 if fmt == "Mall" else 1)
    c.execute("CREATE TABLE raw_stores(store_id TEXT PRIMARY KEY, store_name TEXT, region TEXT, state TEXT, city TEXT, store_format TEXT, opened_date TEXT, square_feet INTEGER)")
    c.executemany("INSERT INTO raw_stores VALUES (?,?,?,?,?,?,?,?)", stores)

    # ---------- products ----------
    products, pid = [], 1000
    for cat, subs in CATALOG.items():
        n = 58
        for i in range(n):
            sub = list(subs)[i % len(subs)]
            lo, hi, margin = subs[sub]
            price = round(math.exp(rng.uniform(math.log(lo), math.log(hi))) // 1 + rng.choice([.0, .49, .95, .99]), 2)
            cost = round(price * (1 - margin) * rng.uniform(.93, 1.07), 2)
            brand = rng.choice(BRANDS[cat])
            pid += 1
            name = f"{brand} {rng.choice(ADJ)} {sub.rstrip('s') if not sub.endswith('ss') else sub} {rng.choice(['', 'II', 'X', 'Plus', 'Mini', 'Max', '2026'])}".replace("  ", " ").strip()
            products.append((f"P-{pid}", f"SKU-{pid}{rng.randint(10, 99)}", name, cat, sub, brand, cost, price))
    c.execute("CREATE TABLE raw_products(product_id TEXT PRIMARY KEY, sku TEXT, product_name TEXT, category TEXT, subcategory TEXT, brand TEXT, unit_cost REAL, list_price REAL)")
    c.executemany("INSERT INTO raw_products VALUES (?,?,?,?,?,?,?,?)", products)
    order = list(range(len(products)))
    rng.shuffle(order)
    pop = {products[i][0]: 1 / ((rank + 1) ** .75) for rank, i in enumerate(order)}
    by_cat = defaultdict(list)
    for p in products:
        by_cat[p[3]].append(p)
    doorbusters = [p[0] for p in sorted((p for p in products if p[3] == "Electronics"), key=lambda p: -pop[p[0]])[:8]]
    prod = {p[0]: p for p in products}

    # ---------- customers ----------
    customers, tiers = [], [("BASIC", .55), ("SILVER", .22), ("GOLD", .15), ("PLATINUM", .08)]
    tier_w = {"BASIC": 1.0, "SILVER": 1.6, "GOLD": 2.4, "PLATINUM": 4.0}
    st_pairs = list(STATE_WEIGHT.items())
    for i in range(1, 2601):
        fn, ln = rng.choice(FIRST), rng.choice(LAST)
        st = wchoice(rng, st_pairs)
        city = rng.choice(STATES[st][1])
        tier = wchoice(rng, tiers)
        signup = date(2021, 1, 1) + timedelta(days=rng.randint(0, 2150))
        customers.append((f"C-{100000 + i}", fn, ln, f"{fn.lower()}.{ln.lower()}{rng.randint(1, 999)}@example.com", f"+1-{rng.randint(201, 989)}-555-{rng.randint(1000, 9999)}",
                          f"{rng.randint(10, 9999)} {rng.choice(['Oak', 'Maple', 'Cedar', 'Pine', 'Elm', 'Lake', 'Hill', 'Park'])} {rng.choice(['St', 'Ave', 'Rd', 'Blvd', 'Ln'])}",
                          city, st, f"{rng.randint(10000, 99999)}", signup.isoformat(), tier, int(rng.random() < .62)))
    c.execute("CREATE TABLE raw_customers(customer_id TEXT PRIMARY KEY, first_name TEXT, last_name TEXT, email TEXT, phone TEXT, street_address TEXT, city TEXT, state TEXT, postal_code TEXT, signup_date TEXT, loyalty_tier TEXT, marketing_opt_in INTEGER)")
    c.executemany("INSERT INTO raw_customers VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", customers)
    cust_ids = [x[0] for x in customers]
    cust_w = [tier_w[x[10]] for x in customers]
    cust_state = {x[0]: x[7] for x in customers}

    # ---------- promotions ----------
    promos = [
        ("TGWEEK10", "Thanksgiving Week 10% Off", "PERCENT", 10, "2026-11-19", "2026-11-29", "ALL", 0),
        ("EARLYBIRD15", "Early Bird 15% Off", "PERCENT", 15, "2026-11-19", "2026-11-25", "DIGITAL", 50),
        ("BF25", "Black Friday 25% Off", "PERCENT", 25, "2026-11-27", "2026-11-27", "ALL", 0),
        ("BFSTORE30", "Black Friday In-Store Doorbuster 30%", "PERCENT", 30, "2026-11-27", "2026-11-27", "STORE", 100),
        ("SMALLBIZ", "Small Business Saturday 15%", "PERCENT", 15, "2026-11-28", "2026-11-28", "ALL", 0),
        ("CYBER20", "Cyber Monday 20% Off", "PERCENT", 20, "2026-11-30", "2026-11-30", "DIGITAL", 0),
        ("CYBERWEEK15", "Cyber Week 15% Off", "PERCENT", 15, "2026-11-30", "2026-12-04", "DIGITAL", 75),
        ("FREESHIPNOW", "$10 Off Orders $75+", "FIXED", 10, "2026-11-19", "2026-12-13", "DIGITAL", 75),
        ("SAVE25", "$25 Off Orders $150+", "FIXED", 25, "2026-11-19", "2026-12-13", "ALL", 150),
        ("SAVE50", "$50 Off Orders $300+", "FIXED", 50, "2026-11-27", "2026-12-06", "ALL", 300),
        ("GIFTSEASON12", "Gift Season 12% Off", "PERCENT", 12, "2026-12-01", "2026-12-13", "ALL", 0),
        ("LOYALTY20", "Loyalty Member 20% Off", "PERCENT", 20, "2026-12-05", "2026-12-13", "ALL", 40),
        ("APPONLY15", "App-Only 15% Off", "PERCENT", 15, "2026-11-19", "2026-12-13", "APP", 0),
        ("WARMUP", "Weekend Warmup 8%", "PERCENT", 8, "2026-12-05", "2026-12-07", "ALL", 0),
    ]
    c.execute("CREATE TABLE raw_promotions(promo_code TEXT PRIMARY KEY, promo_name TEXT, discount_type TEXT, discount_value REAL, start_date TEXT, end_date TEXT, channel_scope TEXT, min_spend REAL)")
    c.executemany("INSERT INTO raw_promotions VALUES (?,?,?,?,?,?,?,?)", promos)

    # ---------- orders + items ----------
    orders, items, oid, iid = [], [], 1000000, 5000000
    test_cust = "C-TEST-001"
    n_lines = [(1, .35), (2, .28), (3, .18), (4, .10), (5, .06), (6, .03)]
    d = START
    ds = (DATA_ASOF.date())
    while d <= END:
        n = daily_orders(d)
        n = int(n * rng.uniform(.93, 1.07))
        for _ in range(n):
            oid += 1
            order_id = f"ORD-{oid}"
            # channel
            if d == THANKSGIVING: store_share = 0.0
            elif d == CYBER_MONDAY: store_share = .06
            elif d == BLACK_FRIDAY: store_share = .52
            else: store_share = .44
            if rng.random() < store_share:
                channel, store_id = "RETAIL_STORE", wchoice(rng, list(store_w.items()))
            else:
                channel, store_id = ("WEB" if rng.random() < .62 else "MOBILE_APP"), None
            is_test = int(rng.random() < .012)
            customer = test_cust if is_test else (None if rng.random() < .05 else rng.choices(cust_ids, weights=cust_w)[0])
            # timestamp
            if channel == "RETAIL_STORE": hour = rng.choices(range(8, 22), weights=[2, 4, 6, 8, 9, 9, 8, 8, 8, 9, 8, 6, 4, 2])[0]
            elif d == BLACK_FRIDAY: hour = rng.choices(range(0, 24), weights=[3, 4, 5, 8, 10, 10, 9, 8, 6, 5, 4, 4, 4, 4, 4, 4, 4, 5, 5, 5, 4, 3, 2, 2])[0]
            else: hour = rng.choices(range(0, 24), weights=[1, 1, 1, 1, 1, 2, 3, 4, 5, 5, 5, 5, 5, 5, 5, 5, 5, 6, 7, 8, 8, 6, 4, 2])[0]
            ts = datetime(d.year, d.month, d.day, hour, rng.randint(0, 59), rng.randint(0, 59))
            # status
            age = (ds - d).days
            if age <= 1: status = wchoice(rng, [("PENDING", .25), ("SHIPPED", .40), ("COMPLETED", .30), ("CANCELLED", .05)])
            elif channel == "RETAIL_STORE": status = wchoice(rng, [("COMPLETED", .965), ("CANCELLED", .035)])
            else: status = wchoice(rng, [("COMPLETED", .42), ("SHIPPED", .22 if age < 8 else .06), ("DELIVERED", .30 if age >= 4 else .1), ("CANCELLED", .035), ("PENDING", .02 if age < 5 else .005)])
            # lines
            k = wchoice(rng, n_lines)
            if customer and customer in cust_ids and cust_w[int(customer.split('-')[1]) - 100001] == 4.0 and rng.random() < .5: k = min(6, k + 1)
            chosen = set()
            lines = []
            for ln in range(1, k + 1):
                if d == BLACK_FRIDAY and rng.random() < .22:
                    p = prod[rng.choice(doorbusters)]
                else:
                    cat = wchoice(rng, [(cname, {"Electronics": 1.3 if d in (BLACK_FRIDAY, CYBER_MONDAY) else .8, "Apparel": 1.1, "Home & Kitchen": 1.0, "Toys": 1.0 if d > THANKSGIVING else .7,
                                                 "Beauty": .7, "Sports & Outdoors": .5, "Grocery & Gourmet": 1.4 if d <= date(2026, 11, 25) else .35}[cname]) for cname in CATALOG])
                    pool = by_cat[cat]
                    p = rng.choices(pool, weights=[pop[x[0]] for x in pool])[0]
                if p[0] in chosen: continue
                chosen.add(p[0])
                qty = wchoice(rng, [(1, .85), (2, .12), (3, .03)])
                price = p[7] if rng.random() > .04 else round(p[7] * .95, 2)
                lines.append([ln, p[0], qty, price, 0.0])
            subtotal = sum(l[2] * l[3] for l in lines)
            # promo
            promo = None
            p_apply = .70 if d == BLACK_FRIDAY else .65 if d == CYBER_MONDAY else .25
            if rng.random() < p_apply:
                ok = [p for p in promos if p[4] <= d.isoformat() <= p[5] and subtotal >= p[7]
                      and (p[6] == "ALL" or (p[6] == "DIGITAL" and channel != "RETAIL_STORE") or (p[6] == "STORE" and channel == "RETAIL_STORE") or (p[6] == "APP" and channel == "MOBILE_APP"))]
                if ok:
                    promo = rng.choice(ok)
                    for l in lines:
                        line_total = l[2] * l[3]
                        l[4] = round(line_total * promo[3] / 100, 2) if promo[2] == "PERCENT" else round(promo[3] * line_total / subtotal, 2)
            utm = wchoice(rng, UTM_WEIGHTS) if channel != "RETAIL_STORE" else None
            pay = "CASH" if channel == "RETAIL_STORE" and rng.random() < .12 else wchoice(rng, [("CARD", .62), ("APPLE_PAY", .14), ("PAYPAL", .14), ("GIFT_CARD", .10)])
            orders.append((order_id, customer, store_id, channel, ts.isoformat(sep=" "), status, promo[0] if promo else None, utm, is_test, pay))
            for l in lines:
                iid += 1
                items.append((f"OI-{iid}", order_id, l[0], l[1], l[2], l[3], l[4]))
        d += timedelta(days=1)
    c.execute("CREATE TABLE raw_orders(order_id TEXT PRIMARY KEY, customer_id TEXT, store_id TEXT, channel_type TEXT, order_ts TEXT, order_status TEXT, promo_code TEXT, utm_channel TEXT, is_test_transaction INTEGER, payment_method TEXT)")
    c.executemany("INSERT INTO raw_orders VALUES (?,?,?,?,?,?,?,?,?,?)", orders)
    c.execute("CREATE TABLE raw_order_items(order_item_id TEXT PRIMARY KEY, order_id TEXT, line_number INTEGER, product_id TEXT, quantity INTEGER, unit_price REAL, discount_amount REAL)")
    c.executemany("INSERT INTO raw_order_items VALUES (?,?,?,?,?,?,?)", items)

    # ---------- returns ----------
    order_meta = {o[0]: o for o in orders}
    returns, rid = [], 700000
    for it in items:
        o = order_meta[it[1]]
        if o[5] not in ("COMPLETED", "SHIPPED", "DELIVERED") or o[8]:
            continue
        p = prod[it[3]]
        rate = RETURN_RATE[p[3]] * (1.3 if o[3] != "RETAIL_STORE" else 1.0) * (1.1 if o[6] else 1.0)
        if rng.random() > rate: continue
        odate = datetime.fromisoformat(o[4])
        rts = odate + timedelta(days=rng.randint(1, 24), hours=rng.randint(0, 9), minutes=rng.randint(0, 59))
        if rts > DATA_ASOF: continue
        qty_ret = it[4] if rng.random() < .85 else max(1, it[4] - 1)
        net_unit = it[5] - it[6] / it[4]
        status = "REJECTED" if rng.random() < .04 else ("PENDING" if (DATA_ASOF - rts).days < 2 and rng.random() < .55 else "PROCESSED")
        reasons = REASONS.get(p[3], DEFAULT_REASONS)
        reason = wchoice(rng, reasons)
        if reason == "LATE_DELIVERY" and o[3] == "RETAIL_STORE": reason = "BUYERS_REMORSE"
        rid += 1
        returns.append((f"RET-{rid}", it[0], it[1], rts.isoformat(sep=" "), reason, qty_ret, round(net_unit * qty_ret, 2), status, "STORE" if o[3] == "RETAIL_STORE" and rng.random() < .8 else "MAIL"))
    c.execute("CREATE TABLE raw_returns(return_id TEXT PRIMARY KEY, order_item_id TEXT, order_id TEXT, return_ts TEXT, reason_code TEXT, quantity_returned INTEGER, refund_amount REAL, refund_status TEXT, return_channel TEXT)")
    c.executemany("INSERT INTO raw_returns VALUES (?,?,?,?,?,?,?,?,?)", returns)

    # ---------- inventory snapshots ----------
    tracked = sorted(prod, key=lambda x: -pop[x])[:34] + rng.sample(sorted(prod, key=lambda x: pop[x])[:300], 12)
    snaps, sn = [], 0
    for snap_date in ("2026-11-22", "2026-11-29", "2026-12-06", "2026-12-13"):
        for s in stores:
            for p_id in tracked:
                base = int(20 + 80 * pop[p_id] / pop[tracked[0]] * (store_w[s[0]] / 8))
                if snap_date == "2026-11-22": oh = int(base * rng.uniform(.8, 1.4))
                elif snap_date == "2026-11-29": oh = int(base * rng.uniform(.0, .7)) if p_id in doorbusters else int(base * rng.uniform(.2, 1.0))
                elif snap_date == "2026-12-06": oh = int(base * rng.uniform(.3, 1.2))
                else: oh = int(base * rng.uniform(.4, 1.3))
                if rng.random() < .03: oh = 0
                sn += 1
                snaps.append((snap_date, s[0], p_id, oh, rng.choice([5, 8, 10, 12, 15]), rng.choice([0, 0, 12, 24, 48])))
    c.execute("CREATE TABLE raw_inventory_snapshots(snapshot_date TEXT, store_id TEXT, product_id TEXT, on_hand_units INTEGER, reorder_point INTEGER, on_order_units INTEGER)")
    c.executemany("INSERT INTO raw_inventory_snapshots VALUES (?,?,?,?,?,?)", snaps)

    # ---------- ad spend (calibrated to attributed digital revenue) ----------
    rev = defaultdict(float)
    line_by_order = defaultdict(float)
    for it in items: line_by_order[it[1]] += it[4] * it[5] - it[6]
    for o in orders:
        if o[7] and not o[8] and o[5] in ("COMPLETED", "SHIPPED", "DELIVERED"):
            rev[(o[4][:10], o[7])] += line_by_order[o[0]]
    regions = ["Northeast", "Southeast", "Midwest", "Southwest", "West"]
    campaigns = {ch: [f"{ch} - {n}" for n in ("Brand", "Holiday Gifting", "Retargeting")] for ch in AD_CHANNELS}
    ads, ad_id = [], 0
    d = START
    while d <= END:
        for ch, roas in AD_CHANNELS.items():
            day_spend = rev.get((d.isoformat(), ch), 0) / roas * rng.uniform(.85, 1.2)
            camp_w = [rng.uniform(.5, 1.5) for _ in campaigns[ch]]
            for ci, camp in enumerate(campaigns[ch]):
                for rg in regions:
                    spend = round(day_spend * camp_w[ci] / sum(camp_w) * rng.uniform(.1, .3), 2)
                    cpm = {"Paid Search": 22, "Paid Social": 11, "Email": 2, "Affiliate": 8, "Display": 5, "Influencer": 14}[ch]
                    impr = int(spend / cpm * 1000 * rng.uniform(.9, 1.1)) if spend else 0
                    clicks = int(impr * rng.uniform(.008, .03))
                    ad_id += 1
                    ads.append((d.isoformat(), ch, camp, rg, impr, clicks, spend))
        d += timedelta(days=1)
    c.execute("CREATE TABLE raw_ad_spend(spend_date TEXT, channel TEXT, campaign_name TEXT, geo_region TEXT, impressions INTEGER, clicks INTEGER, spend REAL)")
    c.executemany("INSERT INTO raw_ad_spend VALUES (?,?,?,?,?,?,?)", ads)
    # QA customer used by test transactions
    c.execute("INSERT INTO raw_customers VALUES ('C-TEST-001','QA','Tester','qa.tester@example.com','+1-555-555-0100','1 Test Way','Testville','CA','90000','2021-01-01','BASIC',0)")
    con.commit()


MARTS_SQL = """
CREATE TABLE dim_date AS
WITH RECURSIVE d(dt) AS (SELECT '2026-11-12' UNION ALL SELECT date(dt,'+1 day') FROM d WHERE dt < '2026-12-31')
SELECT dt AS date_key, dt AS full_date, strftime('%w', dt) AS day_of_week_num,
       CASE strftime('%w', dt) WHEN '0' THEN 'Sunday' WHEN '1' THEN 'Monday' WHEN '2' THEN 'Tuesday' WHEN '3' THEN 'Wednesday' WHEN '4' THEN 'Thursday' WHEN '5' THEN 'Friday' ELSE 'Saturday' END AS day_name,
       CASE WHEN strftime('%w', dt) IN ('0','6') THEN 1 ELSE 0 END AS is_weekend,
       CASE WHEN dt = '2026-11-26' THEN 1 ELSE 0 END AS is_thanksgiving_day,
       CASE WHEN dt = '2026-11-27' THEN 1 ELSE 0 END AS is_black_friday,
       CASE WHEN dt = '2026-11-28' THEN 1 ELSE 0 END AS is_small_business_saturday,
       CASE WHEN dt = '2026-11-30' THEN 1 ELSE 0 END AS is_cyber_monday,
       CASE WHEN dt BETWEEN '2026-11-23' AND '2026-11-29' THEN 1 ELSE 0 END AS is_thanksgiving_week,
       CASE WHEN dt < '2026-11-23' THEN 'PRE_THANKSGIVING' WHEN dt <= '2026-11-29' THEN 'THANKSGIVING_WEEK' WHEN dt <= '2026-12-04' THEN 'CYBER_WEEK' ELSE 'DECEMBER' END AS campaign_phase
FROM d;

CREATE TABLE dim_products AS
SELECT product_id, sku, product_name, category, subcategory, brand, unit_cost, list_price,
       ROUND((list_price - unit_cost) / list_price, 4) AS margin_pct
FROM raw_products;

CREATE TABLE dim_stores AS
SELECT store_id, store_name, region, state, city, store_format, opened_date, square_feet FROM raw_stores;

CREATE TABLE dim_customers AS
SELECT customer_id, first_name, last_name, email AS customer_email, phone AS phone_number,
       street_address || ', ' || city || ', ' || state || ' ' || postal_code AS shipping_address,
       city, state, signup_date, loyalty_tier, marketing_opt_in
FROM raw_customers;

CREATE TABLE dim_promotions AS
SELECT promo_code, promo_name, discount_type, discount_value, start_date, end_date, channel_scope, min_spend FROM raw_promotions;

CREATE TABLE gold_sales_mart AS
SELECT oi.order_item_id, o.order_id, date(o.order_ts) AS order_date, o.order_ts, o.customer_id, oi.product_id, o.store_id,
       o.channel_type, o.utm_channel, o.promo_code, o.order_status, o.is_test_transaction, oi.quantity,
       oi.unit_price, ROUND(oi.quantity * oi.unit_price, 2) AS gross_amount,
       oi.discount_amount AS discount_applied_amount,
       ROUND(oi.quantity * oi.unit_price - oi.discount_amount, 2) AS net_line_amount
FROM raw_order_items oi JOIN raw_orders o USING (order_id);

CREATE TABLE gold_orders_mart AS
SELECT s.order_id, s.order_date, MIN(s.order_ts) AS order_ts, s.customer_id, s.store_id, s.channel_type, s.utm_channel, s.promo_code, s.order_status,
       s.is_test_transaction, COUNT(*) AS line_count, SUM(s.quantity) AS units, ROUND(SUM(s.gross_amount), 2) AS gross_amount,
       ROUND(SUM(s.discount_applied_amount), 2) AS discount_applied_amount, ROUND(SUM(s.net_line_amount), 2) AS order_total
FROM gold_sales_mart s
GROUP BY s.order_id, s.order_date, s.customer_id, s.store_id, s.channel_type, s.utm_channel, s.promo_code, s.order_status, s.is_test_transaction;

CREATE TABLE gold_refunds_mart AS
SELECT r.return_id AS refund_id, r.order_id AS original_order_id, r.order_item_id, date(r.return_ts) AS refund_date, r.return_ts,
       r.reason_code AS refund_reason_code, r.quantity_returned, r.refund_amount, r.refund_status, r.return_channel,
       CASE WHEN SUM(r.refund_amount) OVER (PARTITION BY r.order_id) >= (SELECT order_total FROM gold_orders_mart m WHERE m.order_id = r.order_id) - 0.005 THEN 1 ELSE 0 END AS is_full_refund
FROM raw_returns r;

CREATE TABLE fact_inventory_snapshot AS
SELECT snapshot_date, store_id, product_id, on_hand_units, reorder_point, on_order_units,
       CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END AS is_stockout,
       CASE WHEN on_hand_units <= reorder_point THEN 1 ELSE 0 END AS is_below_reorder_point
FROM raw_inventory_snapshots;

CREATE TABLE fact_ad_spend AS
SELECT spend_date, channel, campaign_name, geo_region, impressions, clicks, spend FROM raw_ad_spend;

CREATE INDEX ix_sales_order ON gold_sales_mart(order_id);
CREATE INDEX ix_sales_date ON gold_sales_mart(order_date);
CREATE INDEX ix_sales_prod ON gold_sales_mart(product_id);
CREATE INDEX ix_orders_date ON gold_orders_mart(order_date);
CREATE INDEX ix_orders_cust ON gold_orders_mart(customer_id);
CREATE INDEX ix_ref_order ON gold_refunds_mart(original_order_id);
"""


def main():
    if RETAIL_DB.exists():
        RETAIL_DB.unlink()
    rng = random.Random(SEED)
    con = sqlite3.connect(RETAIL_DB)
    build_raw(con, rng)
    con.executescript(MARTS_SQL)
    con.commit()
    print("Tables:")
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        print(f"  {t:28s} {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>7,d}")
    con.close()


if __name__ == "__main__":
    main()
