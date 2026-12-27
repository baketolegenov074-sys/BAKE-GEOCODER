"""Real Kazakhstan PBF acceptance gates. Run after building addresses.db."""
import sys
from geocoder_engine import BakeGeocoder, normalize_text

def main():
    """Real Kazakhstan PBF acceptance gates. Run after building addresses.db."""
    import sys
    from geocoder_engine import BakeGeocoder, normalize_text
    
    DB = sys.argv[1] if len(sys.argv) > 1 else "addresses.db"
    checks = []
    with BakeGeocoder(DB) as geo:
        # Shymkent, Nursat residential district, house 15.
        hits = geo.search("мкр Нурсат 15", near=(42.35, 69.60), radius_m=12000, limit=30)
        ok = any(h.kind == "house" and ("15" in h.address or h.address.endswith("15")) for h in hits)
        checks.append(("мкр Нурсат 15", ok, [(h.kind, h.address, h.name) for h in hits[:3]]))
    
        hits = geo.search("Жаныспаева 473", near=(42.3452, 69.6195), radius_m=12000, limit=30)
        ok = any(h.kind == "house" and "473" in (h.address + " " + h.name) for h in hits)
        checks.append(("Жаныспаева 473", ok, [(h.kind, h.address, h.name) for h in hits[:3]]))
    
        hits = geo.search("Школа 88", near=(42.35, 69.60), radius_m=20000, limit=30)
        ok = any("88" in (h.name + " " + h.address) for h in hits)
        checks.append(("Школа 88", ok, [(h.kind, h.name, h.address) for h in hits[:3]]))
    
        result = geo.reverse(42.3452, 69.6195, radius_m=40, street_radius_m=150)
        name = "" if result is None else normalize_text(result.name + " " + result.address)
        ok = "маркатау" in name
        checks.append(("reverse 42.3452,69.6195 -> Маркатау", ok,
                       None if result is None else (result.kind, result.name, result.address)))
    
    for label, ok, detail in checks:
        print(("PASS" if ok else "FAIL") + " | " + label + " | " + repr(detail))
    if not all(x[1] for x in checks):
        raise SystemExit(1)

if __name__ == "__main__":
    main()
