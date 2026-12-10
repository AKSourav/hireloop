const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("hireloop", {
  status: () => ipcRenderer.invoke("auth:status"),
  login: () => ipcRenderer.invoke("auth:login"),
  logout: () => ipcRenderer.invoke("auth:logout"),
  get: (path) => ipcRenderer.invoke("api:request", { method: "GET", path }),
  post: (path, body) => ipcRenderer.invoke("api:request", { method: "POST", path, body }),
  put: (path, body) => ipcRenderer.invoke("api:request", { method: "PUT", path, body }),
  patch: (path, body) => ipcRenderer.invoke("api:request", { method: "PATCH", path, body }),
  del: (path) => ipcRenderer.invoke("api:request", { method: "DELETE", path }),
  signup: (body) => ipcRenderer.invoke("api:signup", body),
  upload: (path, payload) => ipcRenderer.invoke("api:upload", { path, ...payload }),
  openFile: (path, name) => ipcRenderer.invoke("api:open-file", { path, name }),
});
