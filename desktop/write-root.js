// Records which checkout the packaged app drives (the .deb holds only the window; code and data stay in the repo).
const fs = require('fs');
const path = require('path');
fs.mkdirSync(path.join(__dirname, 'build'), { recursive: true });
fs.writeFileSync(path.join(__dirname, 'build', 'root.json'), JSON.stringify({ root: path.resolve(__dirname, '..') }) + '\n');
