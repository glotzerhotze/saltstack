sysctl:
  enabled: true
  params:
    vm.swappiness:
      value: 10
      config: 99-swappiness.conf

    net.ipv4.conf.all.arp_ignore:
      value: 1
      config: 99-arp.conf
    net.ipv4.conf.all.arp_announce:
      value: 2
      config: 99-arp.conf

    net.ipv4.ip_forward:
      value: 1
      config: 99-network.conf

    kernel.sysrq:
      value: 0
      config: 99-kernel.conf
