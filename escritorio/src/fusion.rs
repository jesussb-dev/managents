//! Lo que la persona aprobó de un agente, y por dónde va: sale en su tarjeta y sobre los cambios de su rama. La fusión la
//! lleva el servidor (`managents/fusion.py`); aquí se cuenta.

use gtk::glib::markup_escape_text;
use gtk::prelude::*;

use crate::datos::{Aprobar, Fusion};
use crate::idioma::{t, t_con};
use crate::piezas::{boton_con, columna, etiqueta, parrafo};
use crate::ventana::{Accion, Acciones};

impl Fusion {
    pub fn en_curso(&self) -> bool {
        matches!(self.paso.as_str(), "subiendo" | "pruebas" | "fusionando")
    }

    /// Aún se puede decir que no siga.
    pub fn se_puede_dejar(&self) -> bool {
        self.en_curso() && !self.dejando
    }

    pub fn fallida(&self) -> bool {
        self.paso == "fallida"
    }
}

/// Cómo se llama el paso y su color.
fn paso(cual: &str) -> (String, &'static str) {
    match cual {
        "subiendo" => (t("Aprobado: subiendo su rama…"), "violeta"),
        "pruebas" => (t("Aprobado: se fusionará cuando pase la CI"), "violeta"),
        "fusionando" => (t("Fusionando…"), "violeta"),
        "fusionada" => (t("Fusionado"), "verde"),
        "fallida" => (t("No se ha fusionado"), "coral"),
        _ => (t("No se sabe"), "menor"),
    }
}

/// Lo que se dice debajo: por qué se paró, qué falta y lo que haya que saber.
fn detalles(fusion: &Fusion) -> Vec<String> {
    let mut dichos: Vec<String> = fusion.motivo.iter().cloned().collect();
    if !fusion.esperando.is_empty() {
        dichos.push(t_con("Falta: {cuales}.", &[("cuales", &fusion.esperando.join(", "))]));
    }
    dichos.extend(fusion.aviso.clone());
    dichos
}

pub fn como_va(fusion: &Fusion, acciones: &Acciones) -> gtk::Box {
    let (nombre, clase) = paso(&fusion.paso);
    // Se parte si no cabe: una etiqueta de una línea ensancharía la columna entera.
    let todo = columna(2, &[parrafo(&markup_escape_text(&nombre), &["chico", "negrita", clase]).upcast_ref()]);
    if let Some(pr) = &fusion.pr {
        let (suyas, url) = (acciones.clone(), pr.url.clone());
        let texto = etiqueta(&t_con("PR n.º {numero}", &[("numero", &pr.numero)]), &["enlazado"]);
        let ver = boton_con(&texto, &["suelto"], move || suyas(Accion::AbrirEnlace(url.clone())));
        ver.set_widget_name(&format!("pr-{}", pr.numero));
        ver.set_tooltip_text(Some(&pr.url));
        ver.set_halign(gtk::Align::Start);
        todo.append(&ver);
    }
    for dicho in detalles(fusion) {
        todo.append(&parrafo(&markup_escape_text(&dicho), &["chico", "secundario"]));
    }
    todo
}

/// Lo que va a pasar si se dice que sí.
pub fn que_pasara(aprobar: &Aprobar) -> String {
    if !aprobar.github {
        return t("El proyecto no está en GitHub: se mezcla en su carpeta, sin que pase ninguna CI.");
    }
    let pasos =
        t("Se sube su rama a GitHub, se abre una PR y se fusiona sola cuando pase la CI. Si no pasa, no se fusiona y te aviso.");
    if aprobar.ci {
        return pasos;
    }
    let sin_ci = t("En su rama no hay flujos de GitHub Actions: si no sale ninguna comprobación, se fusiona sin pruebas.");
    format!("{pasos} {sin_ci}")
}

#[cfg(test)]
mod pruebas {
    use super::*;

    fn aprobar(github: bool, ci: bool) -> Aprobar {
        Aprobar { proyecto: "Faro".into(), id: "a".into(), puede: true, porque: None, github, ci, estado: None }
    }

    #[test]
    fn antes_de_aprobar_se_dice_si_habra_ci() {
        assert!(que_pasara(&aprobar(true, true)).ends_with("no se fusiona y te aviso."));
        assert!(que_pasara(&aprobar(true, false)).contains("se fusiona sin pruebas"));
        assert!(que_pasara(&aprobar(false, false)).contains("sin que pase ninguna CI"));
    }

    #[test]
    fn se_cuenta_por_que_se_paro_y_que_falta() {
        let fusion = |paso: &str| Fusion {
            paso: paso.into(),
            commit: "1a".into(),
            pr: None,
            motivo: None,
            aviso: None,
            esperando: vec![],
            dejando: false,
        };
        assert!(detalles(&fusion("pruebas")).is_empty());
        let esperando =
            Fusion { esperando: vec!["Lint".into(), "Pruebas".into()], aviso: Some("Sin red".into()), ..fusion("pruebas") };
        assert_eq!(detalles(&esperando), ["Falta: Lint, Pruebas.", "Sin red"]);
        assert_eq!(detalles(&Fusion { motivo: Some("Por esto".into()), ..fusion("fallida") }), ["Por esto"]);
        for (cual, en_curso) in
            [("subiendo", true), ("pruebas", true), ("fusionando", true), ("fusionada", false), ("fallida", false)]
        {
            assert_eq!(fusion(cual).en_curso(), en_curso, "{cual}");
            assert_eq!(fusion(cual).se_puede_dejar(), en_curso, "{cual}");
            assert!(!Fusion { dejando: true, ..fusion(cual) }.se_puede_dejar(), "{cual}");
            assert_ne!(paso(cual).0, "No se sabe", "{cual}");
        }
    }
}
