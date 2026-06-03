const { app, BrowserWindow, ipcMain, dialog } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');

let mainWindow;

function getEnginePath() {
  // 开发环境：直接用 Python 脚本
  if (app.isPackaged) {
    const platform = process.platform;
    const ext = platform === 'win32' ? '.exe' : '';
    return path.join(process.resourcesPath, 'python-engine', `explain-parser-engine${ext}`);
  }
  // 开发环境用 python3 执行脚本
  return path.join(__dirname, '..', 'python', 'parser.py');
}

function runParser(text) {
  return new Promise((resolve, reject) => {
    const enginePath = getEnginePath();
    const isDev = !app.isPackaged;

    let proc;
    if (isDev) {
      proc = spawn('python3', [enginePath, '--json'], { stdio: ['pipe', 'pipe', 'pipe'] });
    } else {
      proc = spawn(enginePath, ['--json'], { stdio: ['pipe', 'pipe', 'pipe'] });
    }

    let stdout = '';
    let stderr = '';

    proc.stdout.on('data', (data) => { stdout += data.toString(); });
    proc.stderr.on('data', (data) => { stderr += data.toString(); });

    proc.on('close', (code) => {
      if (code === 0 && stdout) {
        try {
          const result = JSON.parse(stdout);
          resolve(result);
        } catch (e) {
          reject(new Error('解析引擎输出异常: ' + e.message));
        }
      } else {
        reject(new Error(`引擎退出 (code=${code}): ${stderr.slice(0, 200)}`));
      }
    });

    proc.on('error', (err) => {
      reject(new Error('无法启动解析引擎: ' + err.message));
    });

    proc.stdin.write(text);
    proc.stdin.end();
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1100,
    height: 750,
    minWidth: 800,
    minHeight: 600,
    title: 'Explain Parser',
    webPreferences: {
      preload: path.join(__dirname, '..', 'preload', 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  if (app.isPackaged) {
    mainWindow.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));
  } else {
    mainWindow.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));
  }
}

app.whenReady().then(createWindow);

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

// IPC: 解析 EXPLAIN 文本
ipcMain.handle('parse-explain', async (event, text) => {
  try {
    const result = await runParser(text);
    return { success: true, data: result };
  } catch (e) {
    return { success: false, error: e.message };
  }
});

// IPC: 打开文件
ipcMain.handle('open-file', async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    filters: [{ name: '文本文件', extensions: ['txt', 'sql', 'md', 'log'] }],
    properties: ['openFile'],
  });
  if (result.canceled) return null;
  const content = fs.readFileSync(result.filePaths[0], 'utf-8');
  return content;
});

// IPC: 保存结果
ipcMain.handle('save-result', async (event, content) => {
  const result = await dialog.showSaveDialog(mainWindow, {
    filters: [{ name: '文本文件', extensions: ['txt', 'md'] }],
    defaultPath: 'explain-result.txt',
  });
  if (result.canceled) return false;
  fs.writeFileSync(result.filePaths[0], content, 'utf-8');
  return true;
});
