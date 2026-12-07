"use strict";
const labels = {
  fresh: "Актуально", stale: "Данные устарели", missing: "Нет данных", incomplete: "Нужен полный снимок",
  available: "Доступен", unavailable: "Недоступен", unknown: "Неизвестно",
  idle: "Свободен", ringing: "Звонит", busy: "Разговаривает", held: "Удержание",
  registered: "Зарегистрирован", rejected: "Ошибка регистрации", not_required: "Регистрация не требуется"
};
let latest = null;
let lastEvent = 0;
let connected = false;
const byId = id => document.getElementById(id);
function element(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}
function tile(title, value, detail) {
  const node = element("div", "", "stat");
  node.append(element("span", title, "muted"), element("strong", value), element("small", detail, "muted"));
  return node;
}
function viewSource(name) {
  const source = latest?.sources[name] ?? {status: "missing", age_seconds: null, data: null};
  const age = source.age_seconds === null ? null : source.age_seconds + (performance.now() - lastEvent) / 1000;
  let status = source.status;
  if (status === "fresh" && age >= 30) status = "stale";
  return {...source, status, fresh: connected && status === "fresh", age};
}
function render() {
  byId("clock").textContent = new Date().toLocaleTimeString("ru-RU");
  const ami = viewSource("ami");
  const os = viewSource("os");
  const browser = byId("browser-status");
  browser.textContent = connected ? "Обновления панели поступают" : "Нет связи с панелью · текущие состояния неизвестны";
  browser.className = connected ? "notice connected" : "notice";
  const sources = byId("sources");
  sources.replaceChildren();
  const collector = latest?.collector ?? {status: "missing", age_seconds: null};
  const collectorAge = collector.age_seconds === null ? null : collector.age_seconds + (performance.now() - lastEvent) / 1000;
  const collectorStatus = collectorAge === null ? "missing" : collectorAge >= 30 ? "stale" : "fresh";
  for (const [title, source] of [["Телефония AMI", ami], ["Метрики ОС", os], ["Связь со сборщиком", {status: collectorStatus, age: collectorAge}]]) {
    const node = element("div", "", "source");
    const status = connected ? source.status : "unknown";
    node.append(element("span", title), element("strong", labels[status], `status ${status}`),
      element("small", source.age === null ? "Снимок ещё не получен" : `Возраст данных: ${Math.floor(source.age)} с`, "muted"));
    sources.append(node);
  }
  const extensions = ami.data?.extensions ?? [];
  byId("summary").replaceChildren(
    tile("Свободны", ami.fresh ? extensions.filter(x => x.availability === "available" && x.occupancy === "idle").length : "—", "Доступны и не заняты"),
    tile("Разговаривают", ami.fresh ? extensions.filter(x => x.occupancy === "busy").length : "—", "По состоянию номера"),
    tile("Недоступны", ami.fresh ? extensions.filter(x => x.availability === "unavailable").length : "—", "Контактная доступность"),
    tile("Активные каналы", ami.fresh ? ami.data.channels : "—", "Не равно числу разговоров")
  );
  byId("extensions-warning").textContent = ami.fresh ? `Номеров в снимке: ${extensions.length}` : "Текущие состояния неизвестны. Ниже — состав последнего полного снимка.";
  const query = byId("search").value.trim().toLocaleLowerCase("ru-RU");
  const found = extensions.filter(x => `${x.id} ${x.name}`.toLocaleLowerCase("ru-RU").includes(query));
  byId("extensions").replaceChildren(...found.map(item => {
    const node = element("article", "", "extension");
    const occupancy = ami.fresh ? item.occupancy : "unknown";
    const availability = ami.fresh ? item.availability : "unknown";
    node.append(element("strong", item.id, "number"), element("span", item.name),
      element("span", labels[occupancy], `status ${occupancy}`), element("small", labels[availability], "muted"));
    return node;
  }));
  if (!found.length) byId("extensions").append(element("p", extensions.length ? "Ничего не найдено." : "Ожидание полного снимка номеров.", "muted"));
  byId("trunks").replaceChildren(...(ami.data?.trunks ?? []).map(item => {
    const node = element("div", "", "row");
    const status = !ami.fresh ? "unknown" : item.disabled ? "disabled" : item.availability;
    const title = item.disabled && ami.fresh ? "Отключён в настройках" : labels[status];
    node.append(element("strong", item.name), element("span", item.technology, "muted"),
      element("span", title, `status ${status}`),
      element("small", ami.fresh ? labels[item.registration] : "Регистрация: нет актуальных данных", "muted"));
    return node;
  }));
  if (!ami.data?.trunks.length) byId("trunks").append(element("p", "Нет данных транков.", "muted"));
  byId("queues").replaceChildren(...(ami.data?.queues ?? []).map(item => {
    const node = element("div", "", "row");
    node.append(element("strong", item.name), element("span", ami.fresh ? `Ожидают: ${item.callers}` : "Ожидают: неизвестно"),
      element("small", ami.fresh ? `Участников: ${item.members} · доступно: ${item.available}` : "Нет актуальных данных участников", "muted"));
    return node;
  }));
  if (!ami.data?.queues.length) byId("queues").append(element("p", "Нет данных очередей.", "muted"));
  byId("server").replaceChildren(...[["CPU", "cpu_percent"], ["Память", "memory_percent"], ["Диск", "disk_percent"]].map(([title, key]) =>
    tile(title, os.fresh ? `${os.data[key].toFixed(1)}%` : "—", os.fresh ? "Синтетический показатель" : "Нет актуальных данных")));
}
byId("search").addEventListener("input", render);
const stream = new EventSource("/events");
stream.addEventListener("overview", event => {
  latest = JSON.parse(event.data);
  lastEvent = performance.now();
  connected = true;
  render();
});
stream.onerror = () => { connected = false; render(); };
setInterval(() => {
  if (performance.now() - lastEvent > 4000) connected = false;
  render();
}, 1000);
render();
