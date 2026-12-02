# Changelog — CRM Commission (crm_commission)

Registro de cambios y guía de funcionamiento del módulo.
Pensado también como apoyo para presentaciones/diapositivas.

---

## [2026-12-02] El "Momento de pago de comisión" ya se respeta (16.0.1.0.6)

### 🐞 Corrección
**Dónde:** Mecánicos → **Reporte mensual** (y el Tablero, que se alimenta de él).

La opción *Momento de pago de comisión (mecánico)* se guardaba pero ningún
cálculo la leía: el reporte siempre contaba los servicios de las órdenes
confirmadas en el periodo, aunque estuviera elegido *Cuando se paga la factura*.

**Ahora:**
- **Al confirmar la cotización:** entran los servicios de las órdenes confirmadas
  en el periodo, con la fecha de la orden (como antes).
- **Cuando se paga la factura:** entran los servicios cuya factura (o nota de
  venta) quedó pagada por completo en el periodo, con la fecha del pago. Si el
  servicio está en varias facturas, cuenta cuando se pagó la última. En el
  reporte, el folio de la comisión lleva también el de la factura.
- El reporte y su PDF dicen debajo de los totales qué servicios se están contando.

### 🛡️ Las comisiones ya pagadas no se tocan
- Al armar el reporte ya no se borra una comisión **pagada** aunque su orden se
  cancele o deje de cumplir la regla; tampoco se muda de periodo.
- *Marcar todas como pagadas* solo marca las pendientes: ya no le cambia la fecha
  ni la forma de pago a las que estaban pagadas.

### 🐞 Otras correcciones del Reporte mensual
- **Descargar PDF** fallaba ("'str' object has no attribute 'name'") en cuanto una
  línea tenía modelo de auto; venía de marzo, cuando ese dato pasó a ser texto.
- Quien solo tiene *Ver Comisiones de Mecánicos* recibía "No puede eliminar
  registros" cuando el reporte quitaba comisiones que ya no aplican: esa limpieza
  ahora corre con permisos de sistema (las pagadas nunca se borran).
- Desmarcar **Pagado** no deshacía el pago: al guardar, la forma de pago que
  seguía puesta la volvía a marcar. Ahora desmarcar Pagado también la borra.

### ✏️ Textos
- La ficha del servicio manda a **Mecánicos → Configuración → Ajustes** (decía
  *Ajustes → Comisiones*, que ya no existe).
- Los ajustes explican en qué periodo cae cada servicio con cada opción y
  recomiendan cambiarla al empezar un periodo.

### ⚠️ Notas de actualización
- Requiere actualizar el módulo: `-u crm_commission`.
- El valor de fábrica es *Cuando se paga la factura*: en una base que nunca cambió
  la opción, el reporte deja de contar las órdenes confirmadas sin cobrar.

---

## [2026-12-01] Ajustes de comisiones dentro del menú Mecánicos

### ✨ Mejora
**Dónde:** Mecánicos → **Configuración → Ajustes**.

Los ajustes que antes solo estaban en *Ajustes → Comisiones* (momento en que nace
la comisión del mecánico, método de cálculo, porcentaje general y visibilidad de
los menús de comisiones) ahora se administran desde el propio menú **Mecánicos**.

**Por qué:** los Ajustes generales de Odoo solo los puede guardar un administrador
completo, y a los clientes no se les da ese acceso.

**Quién lo ve:** los usuarios con el permiso nuevo
**Comisiones → Administrar ajustes de comisiones** (en la ficha del usuario).
Los administradores de Odoo lo tienen siempre.

**Visibilidad de menús** (*Comisiones Mecánicos* / *Comisiones de Ventas*) solo la
ven y la cambian los administradores de Odoo: es quien decide qué tiene contratado
la cuenta. El cliente configura el resto (momento, método y porcentaje).

En *Ajustes → Comisiones* queda solo un botón que abre la pantalla nueva.

---

## [2026-09-11] Las gráficas del tablero ya no crecen sin parar

### 🐞 Corrección
**Dónde:** Comisiones de Ventas → **Tablero** (y Comisiones Mecánicos → Tablero).

Al abrir el tablero, la gráfica de **"Ventas cobradas por vendedor (12 meses)"**
se estiraba hacia abajo sin detenerse hasta dejar la página inservible.

**Por qué pasaba:** la librería de gráficas mide el alto de su contenedor para
dibujarse. Dentro de un tablero el panel no tiene alto propio: lo toma de su
contenido, o sea de la gráfica. Eso forma un círculo (gráfica → panel → gráfica)
y en cada redibujado crecía un poco más.

**Cómo se arregló:** se agregó `static/src/css/board_graph.css`, que le fija un
alto al panel de la gráfica y saca el lienzo del flujo de la página, de modo que
su tamaño ya no pueda empujar al contenedor. Aplica a todas las gráficas de los
dos tableros.

### ⚠️ Notas de actualización
- Requiere actualizar el módulo: `-u crm_commission`.
- Conviene recargar el navegador con caché limpia (Ctrl+Shift+R) para que tome el
  nuevo CSS.

---

## [2026-07-06] Configuración de comisiones de mecánicos

### ✨ Nuevo: Panel de configuración
**Dónde:** Ajustes → Ventas → sección **"Comisiones"** (solo administradores).

Se agregó un panel de configuración con tres bloques:

#### 1. Visibilidad de menús
Dos interruptores independientes para activar/desactivar los menús a todos los usuarios internos:
- **Comisiones Mecánicos** → muestra el menú lateral "Comisiones Mecánicos".
- **Comisiones de Ventas** → muestra el menú lateral "Comisiones de Ventas".

> Para dar acceso a usuarios específicos (no a todos), dejar los switches apagados
> y activar el grupo en la ficha del usuario: pestaña *Derechos de acceso* →
> "Ver Comisiones de Mecánicos" / "Ver Comisiones de Ventas".

#### 2. Momento en que se genera la comisión del mecánico
- **Al confirmar la cotización** → la comisión se contabiliza al confirmar el pedido de venta.
- **Cuando se paga la factura** → la comisión se contabiliza hasta que la factura del cliente queda pagada.

#### 3. Método de cálculo de la comisión del mecánico
- **Comisión costo por hora** (comportamiento original):
  - En la ficha del producto (tipo *Servicio*) se capturan **Horas requeridas** y **Costo por hora (mecánico)**.
  - Fórmula: `costo_por_hora × horas_requeridas × cantidad`.
  - Ejemplo: 3 horas × $75.00 = **$225.00** de comisión.
- **Comisión por porcentaje** (nuevo):
  - En la ficha del producto se captura **Porcentaje mecánico (%)** (valor por defecto).
  - En la línea de la cotización aparece la columna editable **"Porcentaje mecánico"**, precargada desde el producto pero modificable por línea.
  - Fórmula: `precio_unitario × cantidad × porcentaje / 100`.
  - Ejemplo: servicio de $1,000.00 con 15% = **$150.00** de comisión.

### 🖥️ Cambios visuales según el método elegido
- **Ficha del producto** (solo productos tipo *Servicio*):
  - Modo costo por hora → muestra *Horas requeridas* y *Costo por hora*; oculta el porcentaje.
  - Modo porcentaje → muestra *Porcentaje mecánico (%)*; oculta horas y costo por hora.
- **Cotización (líneas de pedido):**
  - Modo costo por hora → columna *Costo mecánico (subtotal)* disponible; el porcentaje se oculta.
  - Modo porcentaje → columna *Porcentaje mecánico* editable (solo en líneas de servicio); el costo mecánico se oculta.
  - La columna **Mecánico** (`mechanic_id`) aparece siempre, igual que antes.
- El porcentaje capturado en la línea se copia automáticamente a la línea de la factura al facturar.

### 🗃️ Cambios técnicos (modelos)
- `res.company` / `res.config.settings`: campos `mechanic_commission_trigger` y `mechanic_commission_calc_method`.
- `product.template`: nuevo campo `porcentaje_comision_mecanico`.
- `sale.order.line`: nuevo campo `porcentaje_comision_mecanico` (editable, se precarga del producto).
- `account.move.line`: nuevo campo `porcentaje_comision_mecanico` (copiado desde la cotización).
- `mechanic.commission.entry`: nuevo campo `calc_method` (método usado al generar la entrada) y
  restricción de unicidad por mecánico + línea de cotización (evita duplicados).
- Wizard de comisiones: el cálculo del pago (`payout`) ahora respeta el método configurado.
- Grupo de seguridad renombrado: "Ver Reporte de Comisiones" → **"Ver Comisiones de Ventas"**.

### ⚠️ Notas de actualización
- Requiere actualizar el módulo: `-u crm_commission`.
- Nueva dependencia: `base_setup` (para el panel de Ajustes).
- El método por defecto es **Comisión costo por hora**, por lo que el comportamiento
  no cambia hasta que se seleccione porcentaje en Ajustes.

---

## Funcionamiento general del módulo (referencia)

### Comisiones de mecánicos — flujo completo
1. **Producto:** se configura el servicio (horas + costo/hora, o porcentaje según el método).
2. **Cotización:** en cada línea de servicio se asigna el **Mecánico** responsable.
   - Las líneas de servicio sin mecánico se resaltan en naranja.
   - No se puede confirmar el pedido si falta mecánico (excepto productos "PAQ*", exentos).
3. **Confirmación / pago de factura** (según configuración): el sistema genera la
   entrada de comisión (`mechanic.commission.entry`) para el mecánico.
4. **Reporte mensual** (menú *Comisiones Mecánicos → Reporte mensual*):
   - Filtros por mecánico (o "Todos"), rango de fechas y estado de pago.
   - KPIs: servicios, horas totales, importe facturado, total a pagar.
   - Registro de pago por línea (efectivo/transferencia) o masivo ("Marcar todas como pagadas").
   - Exportación a PDF con detalle del vehículo (marca, modelo, color).

### Comisiones de ventas — flujo completo
1. **Equipo de ventas:** se define el **% de comisión** en el equipo (CRM → Equipos).
2. Cada factura pagada del vendedor genera su comisión: `subtotal × % del equipo`.
3. **Reporte** (menú *Comisiones de Ventas*): filtros por vendedor, rango y estado;
   registro de pagos individual o masivo; exportación a PDF.

### Grupos de seguridad
| Grupo | Qué habilita |
|---|---|
| Ver Comisiones de Mecánicos | Menú y reporte de mecánicos |
| Ver Comisiones de Ventas | Menú y reporte de ventas |
| Ver Campos de Comisión en Pedidos | Bloque "Comisiones" en el pedido de venta |
| Ver comisiones en lista tree de facturación | Columnas de comisión en la lista de facturas |
