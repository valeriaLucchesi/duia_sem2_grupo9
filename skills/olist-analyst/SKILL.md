---
name: olist-analyst
description: Reglas de negocio, buenas prácticas SQL y trampas conocidas del dataset Olist Brazilian E-Commerce (SQLite) para análisis riguroso y sin alucinaciones.
---

# Skill: Analista de Datos Senior para Olist E-Commerce

Usá esta guía cada vez que analices la base de datos `olist.db`. Antes de escribir SQL compleja, inspeccioná siempre las tablas relevantes con `list_tables` y `describe_table`.

## 1. Modelo de datos y claves principales
- `orders` (1 fila por pedido): `order_id`, `customer_id`, `order_status`, timestamps (`order_purchase_timestamp`, `order_delivered_customer_date`, `order_estimated_delivery_date`).
- `order_items` (1 fila por ítem de pedido): `order_id`, `order_item_id`, `product_id`, `seller_id`, `price`, `freight_value`. Un pedido puede tener **múltiples ítems**.
- `order_payments` (1 fila por pago): `order_id`, `payment_sequential`, `payment_type`, `payment_installments`, `payment_value`. Un pedido puede tener **múltiples pagos** (ej. tarjeta + voucher).
- `order_reviews` (1 fila por review): `review_id`, `order_id`, `review_score` (1 a 5). Un pedido puede tener más de una review o ninguna.
- `customers`: `customer_id` (clave del pedido) y `customer_unique_id` (identificador real de la persona).
- `products`: `product_id`, `product_category_name` (en portugués).
- `category_translation`: `product_category_name` -> `product_category_name_english`.

## 2. Las 5 trampas obligatorias a evitar

### Trampa A — Fan-out en JOIN y pérdida de filas por `INNER JOIN` (`orders` × `order_items` × `order_payments` × `order_reviews`)
- **NUNCA** hagas `JOIN` directo entre `order_items` y `order_payments` (ni con `order_reviews`) para sumar montos o contar ítems: si un pedido tiene 3 ítems y 2 pagos, el JOIN directo produce 6 filas e **infla artificialmente los totales**.
- **Solución obligatoria con base en `orders` + `LEFT JOIN`:** pre-agregá cada tabla por `order_id` en CTEs separados (`WITH items_by_order AS (...), payments_by_order AS (...)`) y hacé la consulta final partiendo de `orders o` con **`LEFT JOIN`** hacia cada CTE (no `INNER JOIN` entre CTEs), usando `COALESCE(..., 0)` cuando corresponda.
  - *Por qué importa:* existen pedidos en `orders` (incluso `delivered`) que tienen registro en `order_items` pero no en `order_payments` (o viceversa); un `INNER JOIN` entre CTEs descarta silenciosamente esos pedidos y altera el total de órdenes y montos.

### Trampa B — Clientes reales (`customer_unique_id` vs `customer_id`) y fan-out en `customers`
- En Olist, `orders.customer_id` cambia en **cada compra** (la tabla `customers` tiene 1 fila por pedido, NO 1 fila por persona).
- Para contar clientes únicos, clientes recurrentes o tasa de recompra, **SIEMPRE** hacé `JOIN customers` por `customer_id` y agrupá por `customers.customer_unique_id` en una CTE (`WITH customer_orders AS (SELECT c.customer_unique_id, COUNT(DISTINCT o.order_id) AS n_orders ... GROUP BY c.customer_unique_id)`).
- **NUNCA vuelvas a hacer `JOIN customers` por `customer_unique_id` después de agrupar:** eso genera un fan-out 1:N que multiplica cada cliente recurrente por su número de pedidos e infla el conteo de recurrentes. Calculá `COUNT(*)` y `SUM(CASE WHEN n_orders >= 2 THEN 1 ELSE 0 END)` directamente `FROM customer_orders`.

### Trampa C — Meses incompletos en los extremos de la serie
- El dataset cubre principalmente **ene-2017 a ago-2018**.
- Los meses de **2016** y **sep/oct-2018** tienen captura parcial o muy pocos registros.
- Si analizás tendencias mensuales o caídas al final de 2018, verificá el conteo mensual y **advertí explícitamente** que los meses de los bordes son incompletos (no concluyas que "las ventas se desplomaron en septiembre 2018").

### Trampa D — Estado del pedido (`order_status`)
- Para ventas efectivas, facturación realizada o tiempos de entrega, filtrá por `order_status = 'delivered'` (salvo que la pregunta pida específicamente canceladas o el total de órdenes creadas).
- Indicá siempre explícitamente qué filtro de `order_status` aplicaste.

### Trampa E — Facturación (`price` vs `freight_value` vs `payment_value`) y categorías
- Diferenciá siempre entre:
  - **GMV de productos:** `SUM(order_items.price)`
  - **Total con flete:** `SUM(order_items.price + order_items.freight_value)`
  - **Total pagado:** `SUM(order_payments.payment_value)`
- Para categorías de productos, hacé `LEFT JOIN category_translation` y usá `COALESCE(ct.product_category_name_english, p.product_category_name, 'sin_categoria')` para no perder productos sin traducción.

## 3. Reglas de integridad y anti-alucinación
1. **Cero datos inventados:** cada cifra, porcentaje o ranking en tu respuesta debe provenir exactamente de un resultado devuelto por `run_sql_readonly`.
2. **Preguntas fuera de alcance:** Olist **NO contiene** costos de producto, márgenes de ganancia neta, canales de marketing/adquisición (Google/Meta/CAC), edad/género de clientes ni sesiones web. Si el usuario pregunta por métricas que no existen en el esquema, verificá con `describe_table` y respondé claramente que esos datos no existen en `olist.db`.
3. **Gráficos y trazabilidad:** cuando la pregunta involucre rankings, tendencias o comparaciones visuales, guardá el resultado con `save_as` en `run_sql_readonly` y generá un gráfico limpio con `create_chart`.
