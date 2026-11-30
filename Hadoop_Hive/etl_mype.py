import os
import pandas as pd
import psycopg2
import oracledb
from pymongo import MongoClient
from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider

os.makedirs("datos_etl", exist_ok=True)


pg_conn = psycopg2.connect(host="localhost", database="mype_seguridad", user="postgres", password="01000011")
df_sucursales = pd.read_sql("SELECT id_sucursal, nombre_sucursal, direccion, comerciante_id_comerciante AS id_comerciante FROM sucursal", pg_conn)


ora_conn = oracledb.connect(user="mype_financiero", password="01000011", dsn="localhost:1521/XEPDB1")
df_ventas = pd.read_sql("""
    SELECT v.id_venta, v.fecha_venta, v.metodo_pago, d.id_variante_sku, d.cantidad, d.subtotal
    FROM venta v JOIN detalle_venta d ON v.id_venta = d.venta_id_venta
""", ora_conn)

df_proveedores = pd.read_sql("""
    SELECT p.id_proveedor, p.ruc_proveedor, p.razon_social,
           COUNT(DISTINCT oc.id_orden) AS total_ordenes_emitidas,
           NVL(AVG(oc.fecha_recepcion - oc.fecha_emision), 0) AS promedio_dias_entrega,
           NVL(SUM(doc.cantidad_recibida) / NULLIF(SUM(doc.cantidad_solicitada), 0) * 100, 100) AS tasa_cumplimiento_items,
           NVL(SUM(oc.total_compra), 0) AS inversion_total_soles
    FROM proveedor p
    LEFT JOIN orden_compra oc ON p.id_proveedor = oc.proveedor_id_proveedor
    LEFT JOIN detalle_orden_compra doc ON oc.id_orden = doc.orden_compra_id_orden
    GROUP BY p.id_proveedor, p.ruc_proveedor, p.razon_social
""", ora_conn)


mongo_client = MongoClient("mongodb://localhost:27017/?directConnection=true")
db_mongo = mongo_client["catalogo"]
categorias_map = {str(c["_id"]): c["nombre_categoria"] for c in db_mongo.categorias.find()}

productos_list = []
for p in db_mongo.productos.find():
    cat_nombre = categorias_map.get(str(p.get("categoria_id")), "General")
    for v in p.get("variantes", []):

        sku_base = "-".join(v["sku"].split("-")[:-1])
        productos_list.append({
            "sku_base": sku_base,
            "sku_completo": v["sku"],
            "id_comerciante": p["id_comerciante"],
            "marca": p["marca"],
            "categoria_principal": cat_nombre,
            "costo_promedio": float(str(v["costo_promedio"]))
        })
df_productos = pd.DataFrame(productos_list).drop_duplicates(subset=["sku_base"])

auth_provider = PlainTextAuthProvider(username='cassandra', password='cassandra')
cluster = Cluster(["127.0.0.1"], auth_provider=auth_provider)
session = cluster.connect("mype_inventario_kardex")
rows_auditoria = session.execute("SELECT id_sucursal, id_variante_sku, diferencia FROM auditoria_stock_diario")
df_auditoria = pd.DataFrame(list(rows_auditoria))




df_ventas.columns = [c.lower() for c in df_ventas.columns]
df_hvc = pd.merge(df_ventas, df_productos, left_on="id_variante_sku", right_on="sku_base", how="left")
df_hvc["anio"] = pd.to_datetime(df_hvc["fecha_venta"]).dt.year
df_hvc["mes"] = pd.to_datetime(df_hvc["fecha_venta"]).dt.month
df_hvc["fecha_completa"] = df_hvc["fecha_venta"].astype(str)

cols_t1 = ["id_venta", "id_comerciante", "id_variante_sku", "categoria_principal", "marca", "cantidad", "subtotal", "metodo_pago", "fecha_completa", "anio", "mes"]
df_hvc[cols_t1].fillna({"id_comerciante": 1, "categoria_principal": "General", "marca": "Genérica"}).to_csv("datos_etl/historico_ventas.csv", index=False, header=False)

df_pred = df_hvc.groupby(["id_comerciante", "categoria_principal"], as_index=False)["cantidad"].sum()
df_pred["semana_proxima"] = "2026-W49"
df_pred["cantidad_estimada_venta"] = (df_pred["cantidad"] * 1.15).round(2)
df_pred["nivel_confianza_modelo"] = 89.5
df_pred["tendencia_mercado"] = "ALZA"
df_pred[["id_comerciante", "categoria_principal", "semana_proxima", "cantidad_estimada_venta", "nivel_confianza_modelo", "tendencia_mercado"]].to_csv("datos_etl/prediccion_demanda.csv", index=False, header=False)


df_proveedores.to_csv("datos_etl/metricas_proveedor.csv", index=False, header=False)


if not df_auditoria.empty:
    df_mermas = pd.merge(df_auditoria, df_sucursales, on="id_sucursal", how="left")
    df_mermas["sku_base"] = df_mermas["id_variante_sku"].apply(lambda x: "-".join(x.split("-")[:-1]) if "-" in x else x)
    df_mermas = pd.merge(df_mermas, df_productos[["sku_base", "costo_promedio"]], on="sku_base", how="left")
    df_mermas["region_peru"] = "Lima"
    df_mermas["valor_merma_soles"] = (df_mermas["diferencia"].abs() * df_mermas["costo_promedio"].fillna(50.0)).round(2)
    df_mermas[["region_peru", "id_sucursal", "nombre_sucursal", "id_variante_sku", "diferencia", "valor_merma_soles"]].to_csv("datos_etl/analisis_mermas.csv", index=False, header=False)

print("¡Archivos ETL generados exitosamente en /datos_etl!")

