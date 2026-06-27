const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const flavor = process.argv[2];
if (flavor !== 'user' && flavor !== 'admin') {
  console.error('Please specify flavor: user or admin');
  process.exit(1);
}

console.log(`Building and syncing flavor: ${flavor}...`);

// 1. Run the vite build for the specific mode/flavor
execSync(`npm run build:${flavor}`, { stdio: 'inherit' });

// 2. Run capacitor sync to copy assets and update plugins
execSync('npx cap sync android', { stdio: 'inherit' });

// 3. Define paths
const srcPublic = path.resolve(__dirname, '../android/app/src/main/assets/public');
const destPublic = path.resolve(__dirname, `../android/app/src/${flavor}/assets/public`);

// Helper to remove directory recursively
function rmDir(dirPath) {
  if (fs.existsSync(dirPath)) {
    fs.rmSync(dirPath, { recursive: true, force: true });
  }
}

// Helper to copy directory recursively
function copyDir(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  const entries = fs.readdirSync(src, { withFileTypes: true });
  for (let entry of entries) {
    const srcPath = path.join(src, entry.name);
    const destPath = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyDir(srcPath, destPath);
    } else {
      fs.copyFileSync(srcPath, destPath);
    }
  }
}

// 4. Move assets
console.log(`Moving assets to ${destPublic}...`);
rmDir(destPublic);
if (fs.existsSync(srcPublic)) {
  copyDir(srcPublic, destPublic);
  console.log('Cleaning up main assets...');
  rmDir(srcPublic);
}

console.log(`Successfully synced flavor ${flavor}!`);
