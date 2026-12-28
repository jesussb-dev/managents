//! «Ponerle nombre» a una sesión o a un agente. Lo guarda el servidor (`managents/nombres.py`).

use std::rc::Rc;
use std::sync::Arc;

use adw::prelude::*;
use gtk::glib;
use serde_json::{json, Value};

use crate::dialogo::{campo, decir, hueco_de_error, Dialogo};
use crate::http::{Cliente, Fallo};
use crate::idioma::t;
use crate::piezas::{bajado, boton, etiqueta, parrafo};
use crate::ventana::mandar;

/// Manda `cuerpo`, con el nombre, a `ruta`. `hecho` recibe lo que contesta, o el fallo si ya no se habla con ManAgents.
pub fn abrir(
    padre: &impl IsA<gtk::Widget>,
    cliente: Arc<Cliente>,
    actual: &str,
    ruta: &'static str,
    cuerpo: Value,
    hecho: impl Fn(Result<Value, Fallo>) + 'static,
) {
    let dialogo = Dialogo::nuevo(&t("Ponerle nombre"), 460);
    let (con_nombre, nombre) = campo(&etiqueta(&t("Nombre"), &["texto", "negrita"]), 80);
    nombre.set_text(actual);
    con_nombre.append(&parrafo(&t("Si lo dejas vacío, vuelve el automático."), &["menor"]));
    let error = hueco_de_error();
    dialogo.cuerpo.append(&con_nombre);
    dialogo.cuerpo.append(&bajado(12, error.clone()));

    let hecho = Rc::new(hecho);
    let guardar = boton(None, &t("Guardar"), &["boton", "fuerte"], || {});
    let partes = (guardar.downgrade(), dialogo.nodo.downgrade(), nombre.clone(), error);
    guardar.connect_clicked(move |_| {
        let (guardar, dialogo, nombre, error) = partes.clone();
        let Some(guardar) = guardar.upgrade() else { return };
        let (cliente, hecho, mut cuerpo) = (cliente.clone(), hecho.clone(), cuerpo.clone());
        cuerpo["nombre"] = json!(*nombre.text());
        guardar.set_sensitive(false);
        decir(&error, None);
        glib::spawn_future_local(async move {
            let contestado = mandar::<Value>(&cliente, ruta, cuerpo).await;
            guardar.set_sensitive(true);
            if let Err(fallo @ Fallo::DelServidor { .. }) = &contestado {
                return decir(&error, Some(&fallo.to_string()));
            }
            if let Some(dialogo) = dialogo.upgrade() {
                dialogo.close();
            }
            hecho(contestado);
        });
    });
    dialogo.botones(&[&dialogo.boton_de_cerrar(&t("Cancelar")), &guardar]);
    dialogo.nodo.set_default_widget(Some(&guardar));
    dialogo.nodo.set_focus(Some(&nombre));
    dialogo.nodo.present(Some(padre));
}
