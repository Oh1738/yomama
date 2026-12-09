// pm2 config: `pm2 start ecosystem.config.js`
module.exports = {
  apps: [
    {
      name: 'wa-assistant',
      script: 'src/index.js',
      cwd: __dirname,
      autorestart: true,
      restart_delay: 10000,
      max_restarts: 50,
      min_uptime: 60000,
      out_file: 'logs/out.log',
      error_file: 'logs/error.log',
      time: true,
    },
  ],
};
