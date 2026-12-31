# Silica X real-world demo: refinement, union, and intersection types

sfn format_id(v: Int | String) -> String {
    ret "ID:" + str(v)
}

sfn main() {
    # Legacy identifier `where` still works because `where` is contextual!
    let where = "Bengaluru"
    sprint(where)

    # Refinement types validated at compile time
    let count: Int where x > 0 = 42
    let pct: Int where n >= 0 und n <= 100 = 85
    sprint(count)
    sprint(pct)

    # Union & intersection types
    let item: Int | String = 1001
    sprint(format_id(item))
    item = "SX-99"
    sprint(format_id(item))

    let score: Numeric & Orderable = 98
    sprint(score)
}
