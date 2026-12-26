//! Los avisos de escritorio. Los pone ManAgents, para que lleguen también con esta ventana cerrada: aquí se encienden y se
//! apagan, y se le dice qué sesión se tiene delante, porque de esa no hacen falta.

use super::*;

/// Cada cuánto se mira qué se tiene delante, y cada cuánto se repite: ManAgents lo olvida a los 15 segundos, por si la ventana
/// ya no está.
const CADA_MIRADA: Duration = Duration::from_secs(1);
const REPETIR: Duration = Duration::from_secs(5);

/// Si hay que decirlo: al cambiar y, mientras se tenga una delante, cada poco.
fn hay_que_decirlo(ahora: &Option<String>, dicha: &Option<String>, hace: Option<Duration>) -> bool {
    ahora != dicha || (ahora.is_some() && hace.is_none_or(|hace| hace >= REPETIR))
}

fn lo_que_mira(terminal: Option<String>) -> Value {
    json!({ "quien": format!("escritorio-{}", std::process::id()), "terminal": terminal })
}

impl Panel {
    pub(super) fn poner_avisos(&self, avisos: datos::Avisos) {
        self.los_avisos.set(Some(avisos));
        self.cabecera.pintar_avisos(avisos);
    }

    pub(super) fn cambiar_avisos(self: &Rc<Self>) {
        let Some(avisos) = self.los_avisos.get() else { return };
        if !avisos.disponible {
            return self.avisar(&t("No hay avisos de escritorio: falta «notify-send» (paquete libnotify)"));
        }
        let panel = self.clone();
        glib::spawn_future_local(async move {
            match mandar::<datos::Avisos>(&panel.cliente, "/api/avisos", json!({ "activos": !avisos.activos })).await {
                Err(fallo) => panel.avisar(&fallo.to_string()),
                Ok(avisos) => {
                    panel.poner_avisos(avisos);
                    panel.avisar(&if avisos.activos {
                        t("Avisos de escritorio encendidos.")
                    } else {
                        t("Avisos de escritorio apagados.")
                    });
                }
            }
        });
    }

    pub(super) fn decir_que_se_mira(self: &Rc<Self>) {
        let panel = Rc::downgrade(self);
        glib::timeout_add_local(CADA_MIRADA, move || {
            let Some(panel) = panel.upgrade() else { return glib::ControlFlow::Break };
            let ahora = match &*panel.vista.borrow() {
                Vista::Terminal(id) if panel.ventana.is_active() => Some(id.clone()),
                _ => None,
            };
            let hay_que = {
                let (dicha, cuando) = &*panel.mirada.borrow();
                hay_que_decirlo(&ahora, dicha, cuando.map(|cuando| cuando.elapsed()))
            };
            if hay_que {
                panel.mirada.replace((ahora.clone(), Some(Instant::now())));
                let cliente = panel.cliente.clone();
                // Si no llega, como mucho sobra un aviso.
                glib::spawn_future_local(async move { mandar::<Value>(&cliente, "/api/mirando", lo_que_mira(ahora)).await.ok() });
            }
            glib::ControlFlow::Continue
        });
    }

    /// Al cerrarse, y esperando a que llegue: si no, durante unos segundos no se avisaría de la que se estaba viendo.
    pub(super) fn dejar_de_mirar(&self) {
        if self.mirada.take().0.is_some() {
            let _ = self.cliente.mandar::<Value>("/api/mirando", &lo_que_mira(None));
        }
    }
}

#[cfg(test)]
mod pruebas {
    use super::*;

    #[test]
    fn se_dice_al_cambiar_y_se_repite_solo_mientras_se_mira_una() {
        let una = || Some("a".to_string());
        let hace = |segundos| Some(Duration::from_secs(segundos));
        assert!(!hay_que_decirlo(&None, &None, None));
        assert!(hay_que_decirlo(&una(), &None, None));
        assert!(!hay_que_decirlo(&una(), &una(), hace(4)));
        assert!(hay_que_decirlo(&una(), &una(), hace(5)));
        assert!(hay_que_decirlo(&None, &una(), hace(1)));
        assert!(!hay_que_decirlo(&None, &None, hace(60)));
    }
}
