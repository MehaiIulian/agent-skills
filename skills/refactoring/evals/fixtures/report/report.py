"""Sales report formatting (no tests yet)."""


def format_report(rows):
    out = []
    total = 0
    for r in rows:
        if r.get("qty") is None:
            continue
        line_total = r["qty"] * r["price"]
        total = total + line_total
        name = r["name"].strip().title()
        if len(name) > 20:
            name = name[:17] + "..."
        out.append(name.ljust(20) + " " + str(r["qty"]).rjust(5) + " " + ("%.2f" % line_total).rjust(10))
    out.append("TOTAL".ljust(20) + " " + "".rjust(5) + " " + ("%.2f" % total).rjust(10))
    return "\n".join(out)
