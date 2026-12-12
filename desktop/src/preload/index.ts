import { contextBridge, ipcRenderer } from 'electron';

type FloatingNoteState = {id:string; token:string; state:string; focus?:boolean; gestureId?:string;
  phase?:'hidden'|'visible'|'armed'; pulse?:boolean};

// The renderer can request this one user-mediated desktop operation.
contextBridge.exposeInMainWorld('breezeDesktop', {
  floatingNote: (action:string, value:unknown) => ipcRenderer.invoke('breeze:floating-note', action, value),
  workbenchZoom: (percent?:number) => ipcRenderer.invoke('breeze:workbench-zoom', percent),
  onFloatingNoteState: (callback:(state:FloatingNoteState) => void) => {
    const listener = (_event:Electron.IpcRendererEvent, state:FloatingNoteState) => callback(state);
    ipcRenderer.on('breeze:floating-note:state', listener);
    return () => ipcRenderer.removeListener('breeze:floating-note:state', listener);
  },
  enemyMini: (action:'status'|'close'|'lock'|'opacity'|'hit-area'|'detail', value?:unknown) => ipcRenderer.invoke('breeze:enemy-mini', action, value),
  onEnemyMiniInput: (callback:(input:{type:'wheel'|'contextmenu';x:number;y:number;deltaY?:number}) => void) => {
    const listener = (_event:Electron.IpcRendererEvent, input:{type:'wheel'|'contextmenu';x:number;y:number;deltaY?:number}) => callback(input);
    ipcRenderer.on('breeze:enemy-mini-input', listener);
    return () => ipcRenderer.removeListener('breeze:enemy-mini-input', listener);
  },
  onEnemyMiniState: (callback:(state:{locked:boolean;opacity:number;alwaysOnTop:boolean}) => void) => {
    const listener = (_event:Electron.IpcRendererEvent, state:{locked:boolean;opacity:number;alwaysOnTop:boolean}) => callback(state);
    ipcRenderer.on('breeze:enemy-mini-state', listener);
    return () => ipcRenderer.removeListener('breeze:enemy-mini-state', listener);
  },
  miniWindow: (action: 'open' | 'status' | 'ignore' | 'interact') => ipcRenderer.invoke('breeze:mini', action),
  onMiniState: (callback: (state: {open: boolean; passthrough: boolean}) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, state: {open: boolean; passthrough: boolean}) => callback(state);
    ipcRenderer.on('breeze:mini-state', listener);
    return () => ipcRenderer.removeListener('breeze:mini-state', listener);
  },
  pickAdbExecutable: (): Promise<string | null> => ipcRenderer.invoke('breeze:pick-adb'),
  dataTools: (action: string, structuredErrors?: boolean) => ipcRenderer.invoke('breeze:data-tools', action, structuredErrors === true),
  exportGarrisonArchive: (route: string) => ipcRenderer.invoke('breeze:garrison-export',route),
  onWorkspaceClose: (callback:() => Promise<{saved:boolean;recoverable:boolean}>) => {
    const listener = (event:Electron.IpcRendererEvent) => {
      const [port] = event.ports;
      if (!port) return;
      const send = (result?:{saved:boolean;recoverable:boolean}) => {
        try {port.postMessage({saved:result?.saved === true,recoverable:result?.recoverable === true});}
        catch { /* The host may already have closed the port after its deadline. */ }
        finally {port.close();}
      };
      void Promise.resolve().then(callback).then(send,() => send());
    };
    ipcRenderer.on('breeze:workspace-close',listener);
    return () => ipcRenderer.removeListener('breeze:workspace-close',listener);
  },
});
