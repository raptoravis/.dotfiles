  // BEGIN managed auto selection
  // A local watchdog verifies HTTPS and the actual exit country before selecting a node.
  const autoSelectName = "⚡ 低延迟精选(脚本)";
  const autoProbeName = "🔎 自动节点检测";
  const autoCandidates = (config.proxies || [])
    .filter(p => /美国|新加坡|日本|韩国/.test(p.name)
      && !/免费|下载|专用|Traffic/.test(p.name))
    .map(p => p.name);
  const autoMembers = ["REJECT", ...new Set(autoCandidates)];
  config["proxy-groups"] = (config["proxy-groups"] || [])
    .filter(group => ![autoSelectName, autoProbeName].includes(group.name));
  config["proxy-groups"].unshift(
    { name: autoSelectName, type: "select", proxies: autoMembers },
    { name: autoProbeName, type: "select", proxies: autoMembers, hidden: true }
  );
  for (const group of config["proxy-groups"]) {
    if (group.name !== autoSelectName && group.name !== autoProbeName
      && /选择|PROXY/.test(group.name) && Array.isArray(group.proxies)
      && !group.proxies.includes(autoSelectName)) {
      group.proxies.unshift(autoSelectName);
    }
  }
  // This listener bypasses normal rules: geolocation must use the candidate's exit.
  config.listeners = (config.listeners || [])
    .filter(listener => listener.name !== "dotfiles-auto-probe");
  config.listeners.push({
    name: "dotfiles-auto-probe", type: "http", listen: "127.0.0.1",
    port: 17891, proxy: autoProbeName
  });
  // END managed auto selection
