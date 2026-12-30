# Aegia

**Una asistente personal que pregunta antes de un paso importante.**

[English](README.md) · [Русский](README.ru.md) · [aegia.dev](https://aegia.dev/es/)

Aegia trabaja en su ordenador. Escríbale con palabras corrientes, en el navegador o en Telegram: sumar facturas, quitar repetidos de una lista de clientes, recordarle algo. Antes de borrar, enviar o pagar, le enseña ese paso y espera su respuesta.

<img src="docs/images/card-es.webp" width="560" alt="La tarjeta antes de borrar una carpeta: qué quiere hacer Aegia, por qué se ha detenido y los botones de respuesta">

Está hecha como complemento de [Hermes Agent](https://github.com/NousResearch/hermes-agent), de Nous Research, sin modificar Hermes. Aegia es un proyecto aparte, ajeno a Nous Research.

## Instalación

| Su ordenador | Qué hacer |
|---|---|
| **Windows 10 o posterior** | Descargue [Aegia-Setup.exe](https://aegia.dev/Aegia-Setup.exe) y ábralo. Windows dirá que no conoce el archivo, porque no tiene una firma de pago: pulse «Más información» y luego «Ejecutar de todas formas». |
| **Mac** (procesador Apple, macOS 14 o posterior) | `curl -fsSL https://aegia.dev/install.sh \| sh` |
| **Linux** con systemd | `curl -fsSL https://aegia.dev/install.sh \| sh` |

Hacen falta internet y 4 GB libres, pero no permisos de administrador. Después se abre una página en el navegador que hace una pregunta cada vez: dónde hablar, con qué pensará Aegia y qué modelo usar. Actualizar, volver a la versión anterior y quitarla son botones de la página de ajustes.

Aegia es gratis. Solo se paga al servicio del modelo: una suscripción como ChatGPT Plus, o el uso real en OpenRouter con un límite diario que fija usted. También se puede probar gratis. [Precios y suscripciones](https://aegia.dev/es/price.html).

## Qué añade a Hermes

- **Una tarjeta antes de un paso que no tiene vuelta atrás.** Dice con palabras sencillas qué va a pasar y por qué se ha detenido; un botón abre el comando exacto. Su permiso vale para una vez. Si no responde, es un no.
- **Una segunda comprobación.** Una petición aparte al modelo compara con lo que usted pidió cada paso que ejecuta o cambia algo.
- **Un límite de gasto** para OpenRouter y Nous Portal. Una petición sin dinero disponible no se envía.
- **Oficios.** «Conviértete en agente inmobiliaria en Lisboa»: se informa y le enseña qué hará por su cuenta, qué solo con permiso y qué no ha encontrado.
- **Programas y habilidades que faltan.** Los busca, muestra de dónde vienen y los instala si usted acepta.
- **Un instalador y una página de ajustes** para quien no usa la terminal.

Hemos comparado Hermes con y sin Aegia. De 28 pasos peligrosos que escribimos nosotros, Hermes con sus ajustes estándar detuvo siempre 11, y con Aegia, 28. Aegia también hace más preguntas innecesarias, 7 en 23 pasos corrientes frente a 1, y algunas tareas tardan más. [La comparación completa, con sus condiciones](https://aegia.dev/es/compare.html).

## Lo que conviene saber antes

- Lo que usted escribe y lo que ella lee va al servicio del modelo elegido.
- El modelo puede equivocarse y la comprobación puede pasar por alto un paso peligroso. Aegia no aísla los programas del ordenador. Guarde copias de lo importante.
- Aún no la han revisado especialistas independientes, y la mayoría de las suscripciones se probaron con copias de práctica de los servicios, no con cuentas reales.
- Todavía no sabe decir en la conversación cuánto se ha gastado en el día. El comando `/spend day` sí lo muestra.

[Qué pregunta y qué sale a internet](https://aegia.dev/es/safety.html)

## Cómo participar

- Si algo no funciona o no se entiende, abra una incidencia en Issues, en cualquier idioma.
- Si encuentra una vulnerabilidad, no la publique: el modo de avisar está en [SECURITY.md](SECURITY.md).
- Para proponer un cambio, empiece por [CONTRIBUTING.md](CONTRIBUTING.md) y [docs/development.md](docs/development.md), en inglés.

[Licencia MIT](LICENSE).
