# ERP / MES Industrial — Gestión Operativa, Costos y Activos de Planta

Aplicación web full-stack desarrollada en **Python + Django 5.2 + Bootstrap 5** para la gestión integral de una planta metalmecánica industrial. Diseñada bajo arquitectura de **monolito modular seguro**, con control de acceso por roles (RBAC), Kardex idempotente, costeo real por orden de producción, custodia de herramientas, mantenimiento de maquinaria y exportación de reportes gerenciales (`.xlsx` y `.ics`).

> **Nota de privacidad:** Todos los datos semilla, ejemplos y documentación del repositorio son **100 % genéricos y anonimizados** para fines académicos (Análisis y Desarrollo de Software — ADSO) y portafolio profesional.

---

## Stack Tecnológico y Seguridad

- **Backend:** Python 3.12+, Django 5.2 LTS, `openpyxl`, `python-dotenv`, `dj-database-url`.
- **Frontend:** Django Templates + Bootstrap 5.3 + Bootstrap Icons.
- **Base de datos:** SQLite en desarrollo (`db.sqlite3`), preparado para migración transparente a **PostgreSQL** en producción mediante `DATABASE_URL`.
- **Seguridad incorporada:**
  - Autenticación nativa de Django con modelo `Usuario` personalizado (`AUTH_USER_MODEL = "core.Usuario"`).
  - Control de acceso por roles (**RBAC**) en servidor mediante `RoleRequiredMixin` + Grupos y Permisos nativos de Django (las vistas restringidas devuelven `HTTP 403` real y excluyen datos financieros del contexto y del Excel según el rol).
  - Protección CSRF obligatoria en todos los formularios `POST`, cookies `HttpOnly` / `SameSite=Lax`, cabeceras `X-Frame-Options=DENY` y manejo estricto de secretos en `.env`.
  - Validación de reglas de negocio en servidor (`full_clean()`, `CheckConstraint`, `UniqueConstraint`, `transaction.atomic()`) y bitácora inmutable `AuditLog`.

---

## Módulos Integrados (5 Pilares Funcionales)

1. **Comercial, Costos y Rentabilidad:**
   - Maestro de clientes, ubicaciones/destinos editables, cotizaciones versionadas con compuerta de **Orden de Servicio aprobada** y tope presupuestal de transporte.
   - Cálculo consolidado de costo real por orden (`Piezas BOM ± Traslados + MOD Taller + Servicios Externos + Fletes Prorrateados + Montaje Contratistas + Reprocesos`) vs. **meta de margen del 60 %**.
2. **Inventario (Kardex Idempotente) y BOM:**
   - Catálogo de materiales con **homologación de códigos antiguos → nuevos** y despiece técnico (BOM) con explosión automática de faltantes contra stock.
   - Kardex *append-only* calculado por SQL (`SUM(entradas) - SUM(salidas)`), bloqueo de duplicados por restricción única y **ajuste por conteo físico** mediante actas sin borrar historial.
3. **Logística, Despachos Parciales, Traslados y Fletes Compartidos:**
   - Remisiones con doble firma (salida del Supervisor descontando Kardex + recepción en campo).
   - Bloqueo automático en estado **`DESPACHO_PARCIAL`** mientras existan piezas faltantes o novedades abiertas.
   - **Traslados contables entre órdenes** (`-origen / +destino`) con efecto neto **`0`** en inventario físico.
   - **Fletes compartidos** con prorrateo manual en pesos o porcentaje (validación estricta de cuadre exacto y alertas por sobretope).
4. **Planta, Contratistas y Custodia de Herramientas:**
   - Programación diaria de operarios y máquinas priorizada por **cronograma de entrega y complejidad técnica** (`ALTA` → `MEDIA` → `BAJA`), bloqueando equipos fuera de estado `OPERATIVA`.
   - Envíos a procesos externos (zincado, galvanizado, temple).
   - **Custodia de herramientas retornables** separada del Kardex de consumo (bajas/extravíos restringidos a `Gerencia`/`Administrador`).
   - Remisiones temporales a contratistas (`EN_POSESION_CONTRATISTA`) que exigen acta de devolución o reposición para cerrar responsabilidad.
   - Costos de montaje en campo y **reclamos de no calidad / reprocesos** (autorización explícita para consumo adicional de material en Kardex).
5. **Mantenimiento, Hoja de Vida y Reportes:**
   - Órdenes de mantenimiento preventivo y correctivo con sincronización automática del estado operativo de la máquina (`EN_MANTENIMIENTO` ↔ `OPERATIVA`) y alertas de vencidos/próximos.
   - **Hoja de Vida consolidada** por máquina (historial, horas de parada vs. producción y costo acumulado). *(Fuera de alcance: vehículos en renting).*
   - **Dashboard Ejecutivo por rol**, **Informe Semanal exportable a `.xlsx`** (6 hojas estilizadas) y **exportador `.ics`** (RFC 5545 con alarma automática 48 h antes).

---

## Matriz de Roles (RBAC)

| Rol | Alcance Principal | Restricciones Clave |
| :--- | :--- | :--- |
| **`Administrador`** | Acceso total a todos los módulos, usuarios, RBAC y auditoría. | Sin borrado físico en Kardex ni `AuditLog`. |
| **`Gerencia / Comercial`** | Clientes, destinos, cotizaciones, órdenes, rentabilidad vs. 60 %, fletes, autorizaciones (bajas/reprocesos), reportes `.xlsx`/`.ics` y `AuditLog`. | Solo lectura en Kardex operativo, planta y mantenimiento. |
| **`Supervisor de Producción`** | BOM, remisiones (firma de salida), traslados, fletes, programación de planta, terceros, contratistas, mantenimiento y reportes operativos. | No edita precios de venta ni autoriza bajas/MP extra de reproceso; no accede a `AuditLog`. |
| **`Almacenista`** | Catálogo, homologación, Kardex (entradas/salidas), conteos físicos, alistamiento de remisiones, novedades y custodia operativa de herramientas. | Sin acceso a precios de venta, márgenes, fletes, montaje, mantenimiento, reportes `.xlsx`/`.ics` ni `AuditLog` (`HTTP 403`). |

---

## Instalación y Ejecución Local

```bash
# 1. Clonar repositorio y crear entorno virtual
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Configurar variables de entorno
cp .env.example .env
# Generar SECRET_KEY y pegarla en .env:
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

# 4. Migraciones y carga de roles + datos demo anonimizados
python manage.py migrate
python manage.py setup_rbac --seed-users
python manage.py seed_sprint2_demo
python manage.py seed_sprint3_demo
python manage.py seed_sprint4_demo
python manage.py seed_sprint5_demo

# 5. Ejecutar pruebas automatizadas y servidor local
python manage.py test core
python manage.py runserver
```

### Usuarios demo locales (solo desarrollo)

| Usuario | Contraseña | Rol |
| :--- | :--- | :--- |
| `admin_erp` | `Admin@2026!` | Administrador |
| `gerencia_comercial` | `Geren@2026!` | Gerencia / Comercial |
| `supervisor_planta` | `Super@2026!` | Supervisor de Producción |
| `almacenista_bodega` | `Almac@2026!` | Almacenista |

---

## Migración a PostgreSQL en Producción

1. Instalar driver: `pip install "psycopg[binary]>=3.2"`.
2. Configurar en `.env`:
   ```ini
   DEBUG=False
   ALLOWED_HOSTS=tu-dominio.com
   CSRF_TRUSTED_ORIGINS=https://tu-dominio.com
   DATABASE_URL=postgres://usuario:clave@servidor:5432/erp_mes_db
   SECURE_SSL_REDIRECT=True
   ```
3. Ejecutar `python manage.py migrate`, `python manage.py setup_rbac` y `python manage.py collectstatic`.
