//! El trabajo en marcha del proyecto que se mira: preguntar por sus servicios y sus agentes, mandarles algo, sus registros
//! e informes, lo que en la ventana envejece solo y el idioma.

use super::*;
use crate::agentes::{clave, repasar, SIN_CONTESTAR};
use crate::cabecera::nombre_de_herramienta;
use crate::datos::{Agente, Agentes, Cambio, DelAgente, FalloDeAgentes, Modelo, Servicios};
use crate::idioma::{self, Textos};
use crate::piezas::{buscar_por_nombre, llevar_a_la_vista};
use crate::registro::{De, DeQuien, Lectura, Registro};

/// Cada cuánto se pregunta, y cada cuánto si algo está cambiando.
const TRANQUILO: Duration = Duration::from_millis(6000);
const DEPRISA: Duration = Duration::from_millis(2500);
/// Sin ninguno vivo, por los agentes se pregunta una de cada tantas veces: es la consulta más cara.
const VUELTAS_SIN_AGENTES: u32 = 4;
/// Lo que se espera a una respuesta, como en la web. A docker y a systemd el servidor les da 8 segundos: pasado esto, el que no
/// contesta es él. Por los agentes puede preguntar a varias herramientas y leer sus informes.
const TOPE_DE_SERVICIOS: Duration = Duration::from_secs(20);
const TOPE_DE_AGENTES: Duration = Duration::from_secs(60);
/// Para que «hace 20 s» no se quede viejo, y para la cuota.
const REFRESCO: Duration = Duration::from_secs(5);
const CADA_CUOTA: u32 = 12;

impl Panel {
    /// Minimizada, en otro escritorio o tapada del todo no se ve, y no se pregunta nada.
    fn a_la_vista(&self) -> bool {
        self.ventana.is_mapped() && !self.ventana.is_suspended()
    }

    pub(super) fn atender_a_si_se_ve(self: &Rc<Self>) {
        let panel = Rc::downgrade(self);
        self.ventana.connect_suspended_notify(move |_| {
            if let Some(panel) = panel.upgrade().filter(|panel| panel.a_la_vista()) {
                panel.cargar();
                glib::spawn_future_local(panel.cargar_cuota());
            }
        });
        let (panel, mut veces) = (Rc::downgrade(self), 0);
        glib::timeout_add_local(REFRESCO, move || {
            let Some(panel) = panel.upgrade() else { return glib::ControlFlow::Break };
            veces += 1;
            if panel.a_la_vista() && panel.en_sesion() {
                panel.refrescar_lo_vivo();
                if veces % CADA_CUOTA == 0 {
                    glib::spawn_future_local(panel.cargar_cuota());
                }
            }
            glib::ControlFlow::Continue
        });
    }

    fn refrescar_lo_vivo(&self) {
        let Vista::Terminal(id) = &*self.vista.borrow() else { return };
        let sesiones = self.sesiones.borrow();
        let Some(sesion) = sesiones.iter().find(|sesion| sesion.datos.id == *id) else { return };
        if sesion.vivo.is_some() && self.con_lado.shows_sidebar() && self.lado.se_ve("vivo") {
            self.columna_viva.refrescar(sesion.vivo.as_ref(), sesion.datos.es_de_agente());
        }
    }

    // ---------- Vigilar ----------

    /// Pregunta ahora y sigue preguntando. Cada llamada deja sin efecto la espera de la anterior.
    pub(super) fn vigilar(self: &Rc<Self>) {
        let vuelta = self.vuelta.get() + 1;
        self.vuelta.set(vuelta);
        let suyo = Rc::downgrade(self);
        glib::spawn_future_local(async move {
            loop {
                let Some(panel) = suyo.upgrade().filter(|panel| panel.vuelta.get() == vuelta) else { return };
                if panel.a_la_vista() {
                    panel.preguntar(vuelta).await;
                }
                let deprisa = panel.registro.borrow().is_some() || panel.marcha.borrow().con_prisa();
                drop(panel);
                glib::timeout_future(if deprisa { DEPRISA } else { TRANQUILO }).await;
            }
        });
    }

    /// Pregunta a la vez por los servicios y por los agentes, y espera a los dos: nunca hay más de una consulta de cada por
    /// vuelta. Un fallo suelto no se dice ni borra lo que se sabía: se vuelve a preguntar enseguida.
    async fn preguntar(self: &Rc<Self>, vuelta: u64) {
        let Some(nombre) = self.proyecto_que_se_ve() else { return };
        let (con_servicios, existe) =
            self.detalle.borrow().as_ref().map_or((false, false), |detalle| (detalle.servicios > 0, detalle.existe));
        let toca = {
            let marcha = self.marcha.borrow();
            marcha.hay_que_preguntar_por_agentes()
                || marcha.falta_ver_alguno(&nombre)
                || self.registro.borrow().is_some()
                || self.sin_agentes.get() >= VUELTAS_SIN_AGENTES
        };
        self.sin_agentes.set(if toca { 0 } else { self.sin_agentes.get() + 1 });
        // Cada una se pinta al llegar: que una tarde no retiene lo que conteste la otra.
        let servicios = con_servicios.then(|| {
            let (panel, nombre) = (self.clone(), nombre.clone());
            glib::spawn_future_local(async move { panel.preguntar_por_servicios(vuelta, &nombre).await })
        });
        if existe && toca {
            self.preguntar_por_agentes(vuelta, &nombre).await;
        }
        if let Some(servicios) = servicios {
            let _ = servicios.await;
        }
        if !self.sigue(vuelta, &nombre) {
            return;
        }
        let abierto = self.registro.borrow().clone();
        if let Some(abierto) = abierto {
            abierto.releer().await;
        }
    }

    /// Lo que llega tarde (se ha mandado algo, se mira otro) ya no vale.
    fn sigue(&self, vuelta: u64, nombre: &str) -> bool {
        self.vuelta.get() == vuelta && self.proyecto_que_se_ve().as_deref() == Some(nombre)
    }

    async fn preguntar_por_servicios(self: &Rc<Self>, vuelta: u64, nombre: &str) {
        let ruta = con_consulta("/api/servicios", &[("nombre", nombre)]);
        let contestado = pedir_con_tope::<Servicios>(&self.cliente, ruta, TOPE_DE_SERVICIOS).await;
        if !self.sigue(vuelta, nombre) {
            return;
        }
        let cambia = {
            let mut marcha = self.marcha.borrow_mut();
            match contestado {
                Ok(Servicios { servicios, .. }) => marcha.poner_servicios(servicios),
                Err(fallo) => marcha.sin_servicios(fallo.to_string()),
            }
        };
        if cambia {
            self.pintar_proyecto();
        }
    }

    async fn preguntar_por_agentes(self: &Rc<Self>, vuelta: u64, nombre: &str) {
        let ruta = con_consulta("/api/agentes", &[("nombre", nombre), ("parcial", "1")]);
        let contestado = pedir_con_tope::<Agentes>(&self.cliente, ruta, TOPE_DE_AGENTES).await;
        if !self.sigue(vuelta, nombre) {
            return;
        }
        match contestado {
            Ok(Agentes { agentes, fallos, tope, modelos }) => {
                {
                    let mut marcha = self.marcha.borrow_mut();
                    (marcha.tope, marcha.modelos) = (Some(tope), modelos);
                }
                self.poner_los_que_contestan(agentes, fallos);
            }
            Err(fallo) => {
                let se_decia = self.lo_que_se_dice();
                let se_suelta = {
                    let mut marcha = self.marcha.borrow_mut();
                    marcha.sin_agentes(fallo.to_string());
                    marcha.no_contesta(nombre)
                };
                let cambia = self.lo_que_se_dice() != se_decia;
                if cambia {
                    self.pintar_proyecto();
                }
                if cambia || se_suelta {
                    repasar(&self.marcha);
                }
            }
        }
    }

    fn lo_que_se_dice(&self) -> (Option<String>, bool) {
        let marcha = self.marcha.borrow();
        (marcha.sin_noticias(), marcha.por_saber())
    }

    /// Cómo quedan después de hacer algo con uno. `None`: ahora no se puede leer, y se pregunta en la vuelta siguiente.
    pub(super) fn poner_como_quedan(self: &Rc<Self>, agentes: Option<Vec<Agente>>) {
        match agentes {
            Some(agentes) => self.poner_agentes(agentes),
            None => self.sin_agentes.set(VUELTAS_SIN_AGENTES),
        }
    }

    /// Los del proyecto que se mira, recién leídos y sin que falte ninguna herramienta.
    pub(super) fn poner_agentes(self: &Rc<Self>, agentes: Vec<Agente>) {
        self.poner_los_que_contestan(agentes, Vec::new());
    }

    fn poner_los_que_contestan(self: &Rc<Self>, agentes: Vec<Agente>, fallos: Vec<FalloDeAgentes>) {
        let se_decia = self.lo_que_se_dice();
        // Con la lista a medias no se sabe si el recién lanzado está: puede ser de la herramienta que falla.
        let entera = fallos.is_empty();
        let cambia_lo_lanzado = self.proyecto_que_se_ve().is_some_and(|proyecto| {
            let mut marcha = self.marcha.borrow_mut();
            if entera {
                marcha.contesta(&proyecto)
            } else {
                marcha.no_contesta(&proyecto)
            }
        });
        let (antes, estrena) = self.marcha.borrow_mut().poner_agentes(agentes, fallos);
        if self.marcha.borrow().agentes == antes && self.lo_que_se_dice() == se_decia {
            if cambia_lo_lanzado {
                repasar(&self.marcha);
            }
            return;
        }
        self.pintar_proyecto();
        repasar(&self.marcha);
        let releer = {
            let detalle = self.detalle.borrow();
            let tareas = detalle.as_ref().map_or(&[][..], |detalle| &detalle.tareas);
            let marcha = self.marcha.borrow();
            marcha.hay_que_releer(antes.as_deref(), tareas) || (estrena && marcha.hay_que_releer(None, tareas))
        };
        if releer {
            self.cargar();
        }
    }

    // ---------- Mandar ----------

    pub(super) fn mandar_al_servicio(self: &Rc<Self>, id: String, que: &'static str) {
        let Some(proyecto) = self.proyecto_que_se_ve() else { return };
        let clave = clave(&proyecto, "servicio", &id);
        let nombre = self.un_servicio(&id).map(|servicio| servicio.nombre);
        let Some(nombre) = nombre.filter(|_| self.marcha.borrow_mut().ocupados.insert(clave.clone())) else { return };
        self.pintar_proyecto();
        let panel = self.clone();
        glib::spawn_future_local(async move {
            let cuerpo = json!({ "proyecto": proyecto, "servicio": id, "accion": que });
            let contestado = mandar::<Servicios>(&panel.cliente, "/api/servicio", cuerpo).await;
            panel.marcha.borrow_mut().ocupados.remove(&clave);
            match contestado {
                Err(fallo) => panel.avisar(&fallo.to_string()),
                Ok(Servicios { servicios, pendiente }) => {
                    if panel.proyecto_que_se_ve().as_ref() == Some(&proyecto) {
                        panel.marcha.borrow_mut().servicios = Some(servicios);
                    }
                    let suyo: [(&str, &dyn std::fmt::Display); 1] = [("servicio", &nombre)];
                    panel.avisar(&match (pendiente, que) {
                        (true, _) => t_con("«{servicio}» tarda: la orden sigue en segundo plano.", &suyo),
                        (_, "arrancar") => t_con("«{servicio}» está arrancando.", &suyo),
                        _ => t_con("«{servicio}» se está parando.", &suyo),
                    });
                }
            }
            panel.pintar_proyecto();
            panel.vigilar();
        });
    }

    fn un_servicio(&self, id: &str) -> Option<datos::Servicio> {
        self.marcha.borrow().servicios.iter().flatten().find(|servicio| servicio.id == id).cloned()
    }

    pub(super) fn un_agente(&self, id: &str) -> Option<Agente> {
        self.marcha.borrow().agentes.iter().flatten().find(|agente| agente.id == id).cloned()
    }

    pub(super) fn mandar_al_agente(self: &Rc<Self>, id: String, que: &'static str) {
        let Some(proyecto) = self.proyecto_que_se_ve() else { return };
        let clave = clave(&proyecto, "agente", &id);
        if !self.marcha.borrow_mut().ocupados.insert(clave.clone()) {
            return;
        }
        if que == "borrar" {
            self.marcha.borrow_mut().borrando = None;
        }
        self.pintar_proyecto();
        let aprobado = self.un_agente(&id).and_then(|agente| agente.fusion).map(|fusion| fusion.commit);
        let panel = self.clone();
        glib::spawn_future_local(async move {
            let mut cuerpo = json!({ "proyecto": proyecto, "accion": que, "id": id });
            if que == "adjuntar" {
                cuerpo["fuera"] = json!(true); // dentro va por `Accion::Adjuntar`
            }
            if que == "fusionar" {
                cuerpo["commit"] = json!(aprobado); // el mismo: no hay que volver a aprobarlo
            }
            let contestado = mandar::<DelAgente>(&panel.cliente, "/api/agente", cuerpo).await;
            panel.marcha.borrow_mut().ocupados.remove(&clave);
            let bien = contestado.is_ok();
            let mismo = panel.proyecto_que_se_ve().as_ref() == Some(&proyecto);
            match contestado {
                Err(fallo) => panel.avisar(&fallo.to_string()),
                Ok(DelAgente { agentes, conservado, .. }) => {
                    if mismo {
                        panel.poner_como_quedan(agentes);
                    }
                    panel.avisar(&match que {
                        "adjuntar" => t("Sesión abierta en una terminal."),
                        "fusionar" => t("Aprobado. Te aviso cuando se fusione, o si no se puede."),
                        "dejar" => t("ManAgents deja de fusionarlo. Su rama y su PR, si la tiene, se quedan."),
                        "parar" => t("Sesión parada. Su conversación y su rama se conservan."),
                        "conservar" => {
                            let donde = conservado.unwrap_or_default();
                            t_con("Informe y registro conservados en {conservado}.", &[("conservado", &donde)])
                        }
                        _ => t("Agente borrado: su sesión, su worktree y su conversación."),
                    });
                }
            }
            panel.pintar_proyecto();
            if bien && mismo && matches!(que, "conservar" | "borrar") {
                panel.cargar(); // y sigue vigilando
            } else {
                panel.vigilar();
            }
        });
    }

    pub(super) fn lanzar(self: &Rc<Self>, linea: u32, texto: String, modelo: Modelo) {
        let Some(proyecto) = self.proyecto_que_se_ve() else { return };
        let clave = clave(&proyecto, "tarea", &texto);
        if !self.marcha.borrow_mut().ocupados.insert(clave.clone()) {
            return;
        }
        repasar(&self.marcha);
        let panel = self.clone();
        glib::spawn_future_local(async move {
            let mut cuerpo = json!({ "proyecto": proyecto, "accion": "lanzar", "linea": linea, "texto": texto });
            cuerpo["herramienta"] = json!(modelo.herramienta);
            if let Some(id) = &modelo.id {
                cuerpo["modelo"] = json!(id);
            }
            let contestado = mandar::<DelAgente>(&panel.cliente, "/api/agente", cuerpo).await;
            match contestado {
                Err(fallo) => {
                    panel.avisar(&fallo.to_string());
                    if matches!(fallo, Fallo::DelServidor { estado: 409, .. }) {
                        panel.cargar(); // la tarea ya no es la que era
                    }
                }
                Ok(DelAgente { agentes, tope, .. }) => {
                    let mismo = panel.proyecto_que_se_ve().as_ref() == Some(&proyecto);
                    match agentes.filter(|_| mismo) {
                        Some(agentes) => panel.poner_agentes(agentes),
                        None => panel.marcha.borrow_mut().lanzado_sin_ver(clave.clone()),
                    }
                    let con_que = match (modelo.herramienta.as_str(), &modelo.id) {
                        ("claude-code", None) => None,
                        ("claude-code", Some(_)) => Some(modelo.nombre.clone()),
                        (otra, _) => Some(format!("{} ({})", nombre_de_herramienta(otra), modelo.nombre)),
                    };
                    let lanzado = con_que
                        .map_or_else(|| t("Agente lanzado."), |con| t_con("Agente lanzado con {modelo}.", &[("modelo", &con)]));
                    let tope = tope.unwrap_or_default();
                    let hasta = t_con("Trabaja en su rama y se parará solo a los {tope} minutos.", &[("tope", &tope)]);
                    panel.avisar(&format!("{lanzado} {hasta}"));
                }
            }
            panel.marcha.borrow_mut().ocupados.remove(&clave);
            repasar(&panel.marcha);
            panel.vigilar();
        });
    }

    /// Pregunta en el sitio si se borra ese agente o, con `None`, quita la pregunta.
    pub(super) fn preguntar_por_agente(self: &Rc<Self>, id: Option<String>) {
        let antes = std::mem::replace(&mut self.marcha.borrow_mut().borrando, id.clone());
        let vez = self.preguntas.get() + 1;
        self.preguntas.set(vez);
        self.pintar_proyecto();
        if let Some(id) = &id {
            let nombre = format!("borrar-{id}");
            dar_el_teclado(&self.identidad, &nombre);
            // La pregunta sale al pie de la tarjeta, que puede quedar fuera de lo que se ve.
            if let Some(pregunta) = buscar_por_nombre(self.identidad.upcast_ref(), &nombre) {
                llevar_a_la_vista(&pregunta);
            }
            let suyo = Rc::downgrade(self);
            glib::timeout_add_local_once(SIN_CONTESTAR, move || {
                if let Some(panel) = suyo.upgrade().filter(|panel| panel.preguntas.get() == vez) {
                    panel.marcha.borrow_mut().borrando = None;
                    panel.pintar_proyecto();
                }
            });
        } else if let Some(antes) = antes {
            dar_el_teclado(&self.identidad, &format!("pedir-borrar-{antes}"));
        }
    }

    // ---------- Registros e informes ----------

    /// La ventana donde se leen, si no hay otra delante.
    fn abrir_registro(self: &Rc<Self>, poner: impl FnOnce(&Rc<Registro>)) {
        if self.ventana.visible_dialog().is_some() {
            return;
        }
        let suyo = Rc::downgrade(self);
        let abierto = Registro::nuevo(&self.ventana, self.cliente.clone(), &self.acciones, move || {
            let ido = suyo.upgrade().and_then(|panel| panel.registro.take());
            drop(ido);
        });
        self.registro.replace(Some(abierto.clone()));
        poner(&abierto);
        self.vigilar();
    }

    pub(super) fn leer_servicio(self: &Rc<Self>, id: &str) {
        let (Some(proyecto), Some(servicio)) = (self.proyecto_que_se_ve(), self.un_servicio(id)) else { return };
        self.abrir_registro(|abierto| abierto.leer(Lectura::de_servicio(&proyecto, &servicio)));
    }

    pub(super) fn leer_agente(self: &Rc<Self>, id: &str, que: De) {
        let (Some(proyecto), Some(agente)) = (self.proyecto_que_se_ve(), self.un_agente(id)) else { return };
        self.abrir_registro(|abierto| match que {
            De::Informe | De::Cambios => abierto.leer_informe(DeQuien::agente(&proyecto, &agente.tarea, &agente.id), que),
            _ => abierto.leer(Lectura::de_agente(&proyecto, &agente)),
        });
    }

    /// El informe que dejó el agente de una tarea por revisar: el conservado o su borrador.
    pub(super) fn leer_informe_de(self: &Rc<Self>, linea: u32) {
        let Some(proyecto) = self.proyecto_que_se_ve() else { return };
        let tarea = self.detalle.borrow().as_ref().and_then(|d| d.tareas.iter().find(|tarea| tarea.linea == linea).cloned());
        let Some(tarea) = tarea else { return };
        let texto = notas::sin_etiquetas(&tarea.texto);
        let titulo = texto.split(" → ").next().unwrap_or_default();
        let de_quien = match (&tarea.informe, &tarea.borrador) {
            (Some(fichero), _) => DeQuien::fichero(&proyecto, titulo, fichero),
            (None, Some(id)) => DeQuien::agente(&proyecto, titulo, id),
            (None, None) => return,
        };
        self.abrir_registro(|abierto| abierto.leer_informe(de_quien, De::Informe));
    }

    pub(super) fn ver_informes_guardados(self: &Rc<Self>) {
        let Some(proyecto) = self.proyecto_que_se_ve() else { return };
        let guardados = self.detalle.borrow().as_ref().map(|detalle| detalle.informes.clone()).unwrap_or_default();
        self.abrir_registro(|abierto| abierto.ver_guardados(&proyecto, guardados));
    }

    // ---------- Escena e idioma ----------

    pub(super) fn volver_a_montar(&self, con_escena: bool) {
        montar(&self.ventana, self.cliente.clone(), self.opciones.clone(), con_escena);
    }

    pub(super) fn poner_escena(&self, puesta: bool) {
        if puesta == self.escena.is_some() || self.ventana.visible_dialog().is_some() {
            return;
        }
        self.recordar(|recuerdo| recuerdo.sin_escena = !puesta);
        // Quién pinta la ventana se decide al arrancar (`main.rs`): por el procesador, la escena iría a tirones.
        if puesta && self.ventana.renderer().is_some_and(|quien| quien.type_().name() == "GskCairoRenderer") {
            return self.avisar(&t("La escena 3D vuelve la próxima vez que abras la aplicación."));
        }
        self.volver_a_montar(puesta);
    }

    /// Los textos ya puestos son del idioma de antes: se vuelve a montar la ventana entera, que se queda donde estaba. Las
    /// sesiones son del servidor y llegan otra vez con la foto.
    pub(super) fn cambiar_de_idioma(self: &Rc<Self>, codigo: String) {
        if codigo == idioma::actual().idioma || self.ventana.visible_dialog().is_some() {
            return;
        }
        let panel = self.clone();
        glib::spawn_future_local(async move {
            let hecho = match mandar::<Cambio>(&panel.cliente, "/api/idioma", json!({ "idioma": codigo })).await {
                Ok(_) => pedir::<Textos>(&panel.cliente, "/api/textos".into()).await,
                Err(fallo) => Err(fallo),
            };
            match hecho {
                Err(fallo) => panel.avisar(&fallo.to_string()),
                Ok(textos) => {
                    idioma::poner(textos);
                    panel.volver_a_montar(panel.escena.is_some());
                }
            }
        });
    }
}
