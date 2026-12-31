# Silica X real-world demo: structured data & JSON processing pipeline
use json

struct Order {
    id: Int
    item: String
    qty: Int where q > 0
}

sfn total_qty(orders: List<Order>) -> Int {
    let sum: Int = 0
    per o in orders {
        sum = sum + o.qty
    }
    ret sum
}

sfn main() {
    let o1 = Order(id: 1, item: "keyboard", qty: 2)
    let o2 = Order(id: 2, item: "mouse", qty: 5)
    let orders = [o1, o2]
    sprint("orders=" + str(len(orders)))
    sprint("total_qty=" + str(total_qty(orders)))

    let summary = {"count": len(orders), "total_qty": total_qty(orders)}
    sprint(json.stringify(summary))
}
