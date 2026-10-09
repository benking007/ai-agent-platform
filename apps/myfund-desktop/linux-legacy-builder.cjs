// Preserve the existing Linux remote-site shell while Mac/Windows share local UI.
module.exports = {
  appId: 'work.myfund.desktop', productName: 'MyFund',
  extraMetadata: { main: 'src/main.cjs' },
  directories: { output: 'release' },
  files: ['src/**/*', 'package.json', '!node_modules/**/*'],
  linux: { target: ['deb'], category: 'Office', icon: 'resources/icon.png', maintainer: 'MyFund <support@myfund.work>' },
};
