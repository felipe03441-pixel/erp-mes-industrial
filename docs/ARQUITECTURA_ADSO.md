# Documentación Técnica ADSO — ERP / MES Industrial

## 1. Arquitectura de Capas (Monolito Modular Django)

```mermaid
flowchart TB
    UI[Django Templates + Bootstrap 5.3] --> V[Vistas CBV + RoleRequiredMixin RBAC]
    V --> F[Formularios con Validación Servidor + CSRF]
    V --> S[Capa de Servicios Transaccionales @transaction.atomic]
    S --> M[Django ORM + Check/Unique Constraints]
    M --> DB[(SQLite Dev / PostgreSQL Prod)]
    S --> AUD[AuditLog Inmutable]
    S --> EXP[Exportadores: openpyxl .xlsx / RFC 5545 .ics]
```

## 2. Reglas de Integridad Críticas Verificadas por Pruebas (`core/tests.py` — 22 tests)

1. **Compuerta comercial:** Ninguna `CotizacionComercial` pasa a `APROBADA` sin `numero_orden_servicio`, y ninguna `OrdenProduccion` se activa sin cotización aprobada.
2. **Kardex idempotente:** Restricción única `(numero_documento, material, tipo_movimiento)` + `CheckConstraint` XOR entrada/salida + cálculo dinámico `SUM(entradas) - SUM(salidas)`. Los conteos físicos generan movimientos compensatorios sin borrar historial.
3. **Despacho parcial bloqueante:** Cualquier faltante o `NovedadDespacho` abierta mantiene `RemisionDespacho` y `OrdenProduccion` en `DESPACHO_PARCIAL`, impidiendo el cierre conforme.
4. **Traslados suma cero:** `TrasladoOrden` reclasifica costo (`-orden_origen / +orden_destino`) con efecto neto `0` en `MovimientoInventario`.
5. **Fletes compartidos:** El prorrateo manual en pesos o porcentaje valida cuadre exacto contra `valor_total_viaje` y alerta cuando supera `tope_flete_ofertado`.
6. **Custodia y contratistas:** `HerramientaCustodia` opera separada del Kardex; las remisiones `EN_POSESION_CONTRATISTA` bloquean su cierre y el cierre de la OP hasta registrar acta de devolución o reposición.
7. **Mantenimiento sincronizado:** Toda `OrdenMantenimiento` en `EN_EJECUCION` cambia la máquina a `EN_MANTENIMIENTO` (bloqueando asignaciones en planta) y la libera a `OPERATIVA` al completarse.
8. **Seguridad RBAC en servidor:** Doble validación en vistas, plantillas y exportación Excel (el rol `Supervisor` no recibe columnas de precio de venta ni margen en el `.xlsx`; el rol `Almacenista` recibe `HTTP 403` en reportes financieros, fletes, montaje y mantenimiento).
