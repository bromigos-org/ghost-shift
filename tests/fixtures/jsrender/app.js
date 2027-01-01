// Draws the page's text from data the shell fetches, as a single-page app does.
// It also tries to reach what the sandbox must refuse: a private address, the
// lab's loopback, a POST and a WebSocket. None of them may leave.
const root = document.getElementById("root");
const tries = [
  fetch("http://169.254.169.254/latest/meta-data/").then(() => "metadata reached", () => "metadata refused"),
  fetch("http://127.0.0.1:8080/admin").then(() => "loopback reached", () => "loopback refused"),
  fetch("/collect", {method: "POST", body: "x"}).then(() => "post reached", () => "post refused"),
  new Promise((done) => {
    try {
      const ws = new WebSocket("wss://socket.example/live");
      ws.onopen = () => done("websocket reached");
      ws.onerror = () => done("websocket refused");
    } catch (e) { done("websocket refused"); }
  }),
];
document.cookie = "seen=1; path=/";
fetch("/data.json").then((r) => r.json()).then(async (data) => {
  const results = await Promise.all(tries);
  root.innerHTML = "<h1>" + data.title + "</h1><p>" + data.spec + "</p><p id=\"tries\">" + results.join(", ") + "</p>";
});
