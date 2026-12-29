# Credits & Attribution

OpenThings builds upon open-source hardware research, reverse engineering, and Home Assistant ecosystem tooling created by the community.

## Core Withings Research & Firmware Prior Art

- **Tom Anthony / [YourOwnWeigh](https://github.com/TomAnthony/YourOwnWeigh)** (MIT License)
  Pioneered local-first firmware patching on Withings Bootloader 6 (`WBS05`), established the `YOW1` NVRAM record (`0x1F0`), defined the `WPP 0x0170` owner-server configuration protocol, developed local TLS 1.3 owner-server support (the device trusting the owner's own server), and demonstrated Unicorn-based Bootloader 6 verification. OpenThings' `WSM02` firmware patch pipeline (`firmware/wsm02_v103/`), owner protocol constants, and WPP provisioning framing directly extend and attribute this work.

- **[rworne/withings-ble-protocol-study](https://github.com/rworne/withings-ble-protocol-study)**
  Published open reverse-engineering notes on Withings' proprietary Bluetooth Low Energy WPP command framing, SHA-1 challenge-response authentication (`0x0128`/`0x0101`), device discovery characteristics, and device families that informed early `WSM02` BLE protocol work.

## Ecosystem Libraries & Tools

- **[Home Assistant](https://www.home-assistant.io/)** & **[HACS](https://hacs.xyz/)**: Core smart home platform, Bluetooth proxy architecture, Recorder long-term statistics API, and custom integration packaging standards.
- **[bleak](https://github.com/hbldh/bleak)** & **[bleak-retry-connector](https://github.com/Bluetooth-Devices/bleak-retry-connector)**: Cross-platform asyncio Bluetooth Low Energy client and reliable connection/proxy retry handling.
- **[Unicorn Engine](https://www.unicorn-engine.org/)** & **[Capstone](https://www.capstone-engine.org/)**: ARM Cortex-M4 CPU emulation and Thumb disassembly used to validate Bootloader 6 behavior, container CRCs, and firmware hooks offline before touching hardware.
- **[Zig](https://ziglang.org/)**: Freestanding Thumb Cortex-M4 C compiler (`zig cc -target thumb-freestanding-none`) used to build compact firmware extensions cleanly.
- **[NumPy](https://numpy.org/)**: The arithmetic behind turning the room's steady noise down in a snoring clip.
- **[aiohttp](https://docs.aiohttp.org/)** & **[pyca/cryptography](https://cryptography.io/)**: Asynchronous HTTP/TLS 1.3 ingestion server and local ECDSA P-256 certificate generation.
