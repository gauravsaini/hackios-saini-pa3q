# Galaxy S20 Ultra iOS 26 포트 — 0166

대상: **SM-G988N / z3q / Snapdragon 865 / Adreno 650**. 시스템 입력은 iPhone12,3(D421AP)의 **iOS 26.5.2 / 23F84**였다. 2026-11-23 기기 시험 기준이며, iOS 27 실험과 분리한 소스 스냅샷이다. 기존 저장소 루트의 `common/build.sh`는 iOS 16 경로다. iOS 26에 그대로 사용하면 안 된다.

## 확인한 동작

| 항목 | iOS 26에서 확인한 범위 |
|---|---|
| 부팅 | UFS의 전용 `darwin` 영역에서 잠금 화면·홈 화면 진입 |
| CPU | XNU 7코어 동작. 물리 코어 0은 USB/UFS 상주 로더가 사용 |
| 터치 | Samsung sec_ts 인식·센싱·잠금 해제·홈 화면 터치 |
| GPU | A650 네이티브 백엔드, HotMetal2 → metal2vulkan → Turnip 경로에서 UI GPU 작업 완료 |
| 표시 | 0166에서 기본 IOSurface를 패널 스캔아웃과 분리. 사용자가 깜박임 소멸 또는 큰 감소 확인 |
| 속도 | 활동 중 5초 구간 56.2 / 60.0 / 58.2fps 관찰. 장시간 벤치마크나 120Hz 검증 아님 |
| CPU 주파수 | `z3q_cpufreq=1` 하드웨어 LUT 제한 프로필. 읽기값 약 1708 / 2150 / 2361MHz |
| 종료 | `oem stop`으로 BSD sync·HFS 언마운트 요청. 하드웨어 리셋 전에 완료 로그 확인 필요 |

아이콘·글리프 효과·배경화면 일부가 누락된다. 장시간 안정성도 확인되지 않았다. GPU 가속 동작은 모든 Metal API·게임·앱 호환을 의미하지 않는다. 디스플레이는 GPU 렌더 후 CPU 복사로 패널에 표시한다.

**iOS 16에서의 Wi-Fi·볼륨 키·충전 결과를 iOS 26의 결과로 간주하지 않는다.** 이 스냅샷은 iOS 26의 Wi-Fi, Bluetooth, LTE, 오디오, 마이크, GPS, 카메라, 실배터리 잔량·충전 제어, USB 파일 전송·SSH, 120Hz를 검증된 기능으로 발표하지 않는다. 시험 인자는 `sweetbattery=0`이며 배터리 표시는 정적 대체값이다. 로더 USB 명령은 iOS USB 네트워크와 별개다.

## 포함한 내용

- `kernel-overlay/`: Apple 공개 XNU `xnu-12377.121.6` 기준 변경·추가 소스 전체. 적용 순서가 누락된 옛 패치에 의존하지 않도록 실제 0166 작업 트리에서 추출했다.
- `kernel-source-manifest.json`: 기준 커밋, 파일별 SHA256, 삭제 목록.
- `patches/0152..0166`: 개발 순서별 기록. 일부 최초 추가 파일은 앞선 패치에 완전히 들어 있지 않으므로 **깨끗한 트리 재구성에는 overlay를 사용한다. 두 방식을 겹쳐 적용하지 않는다.**
- `loader/`: 16/26 ABI 분기, UEFI UFS 프록시, 768MiB GPU 풀 분리, 실행 중 로그·화면 수집 코드. EFI 소스이며 삼성 BOOT 이미지가 아니다.
- `phone/metal2`, `phone/turnip`, `tools`: 렌더러·ABI·빌드 소스와 펌웨어 헤더 생성 도구.
- `tested-profile.json`: 시험 결과와 기존 산출물 해시. 바이너리 자체는 배포하지 않는다.
- `profiles/`: 제한된 UI Metal 클라이언트 목록, Turnip 디버그 설정, 잘리지 않게 줄인 180초 진단 인자. 줄인 인자는 새 기기 시험 전이다.

Apple 시스템·공유 캐시·SDK·DeviceTree, Qualcomm/Samsung 펌웨어, UEFI vendor 바이너리, 기기 백업·로그·인증 정보·Wi-Fi 설정은 포함하지 않는다. 이 소스만 복제해서 완성 ROM이 바로 생성되는 상태는 아니다.

## 소스 준비

별도 작업 폴더에서 다음을 실행한다. Python 3.9 이상이 필요하다.

```sh
git clone --branch xnu-12377.121.6 --depth 1 https://github.com/apple-oss-distributions/xnu.git xnu-ios26
python3 ios26/tools/apply-kernel-overlay.py
python3 ios26/tools/apply-kernel-overlay.py --xnu xnu-ios26 --apply
python3 ios26/tools/gen-z3q-gpu-firmware.py /path/to/private/fw-gpu --xnu xnu-ios26
```

펌웨어는 본인 기기에서 확보한 `a650_gmu.bin`, `a650_sqe.fw`, `a650_zap.mdt`, `a650_zap.b02`가 필요하다. 생성되는 `z3q_gpu_firmware.private.h`는 비공개 빌드 입력이며 커밋하지 않는다.

## 빌드에 필요한 나머지 환경

실제 시험은 macOS/Xcode, `blacktop/darwin-xnu-build`의 MIG·CTF·fakeroot 의존성이 이미 준비된 환경에서 했다. `upstream.lock.json`에 버전을 고정했다. `tools/build-xnu.sh`는 **초기 환경 구축기가 아닌 증분 빌드 스크립트**다. `ios26/work/dxb/xnu`에 위 소스를 두고 `ios26/work/dxb/fakeroot`, `ios26/work/bin`, CoreEntitlements 헤더 등을 먼저 준비해야 한다. 의존성 초기 구축은 고정된 [상위 포트의 커널 워크플로](https://github.com/nithinyadavamaraboina-online/IOS-26-Hot/blob/d249939b9c36380afaee1a76cf167aeee8347475/.github/workflows/xnu.yml)를 참고한다. 그 워크플로가 적용하는 옛 SWEET 패치를 overlay 위에 재적용하면 안 된다.

```sh
bash ios26/tools/build-xnu.sh
```

깨끗한 새 Mac에서 전체 의존성 구축부터 재현하는 과정은 아직 검증하지 않았다. 커널·로더 소스와 사용자 공간 시스템 이미지 제작은 서로 다른 단계다. 공유 캐시의 ARM64e 명령 변환, HFS 소유권·권한 복원, 파일시스템 검사, iOS 26용 호환 라이브러리 및 HotMetal2 설치가 별도로 필요하다. 검증한 HFS 이미지는 28GiB였지만 다른 기기에 같은 파티션 배치를 만들라는 뜻은 아니다.

HotMetal2 소스는 `phone/metal2`에 있다. Turnip/Mesa 및 Rust 번역기 소스·패치, iOS 컴파일 도구와 SDK를 준비한 뒤 `tools/build-turnip-ios.sh`, `tools/build-m2v-bridge.sh`, `phone/metal2/build.sh` 순서로 빌드한다. 각 스크립트의 고정 버전·로컬 의존 경로를 먼저 확인한다. 완성된 `HotMetal2.bundle`은 `/System/Library/Extensions/`에, `profiles/mtl2-*`는 `/private/var/local/`에 설치한다. 일반 API 지원이나 새 SDK 호환을 보장하지 않는다.

## 로더와 진단 부팅

로컬 iOS 26 펌웨어에서 추출한 D421AP ADT로 identity26을 생성한다. `clang`, `lld-link`가 PATH에 있어야 한다.

```sh
ios26/tools/build-loader.sh /path/to/DeviceTree.d421ap.adt
```

결과는 `ios26/out/loader/loader.efi`다. 삼성용 UEFI/shim/DTB/ramdisk로 BOOT를 별도로 포장해야 하며, UEFI 엔트리 이름은 **`loader.efi`**를 유지한다. EFI 파일 자체를 BOOT에 쓰지 않는다. 기존 Android BOOT 백업과 복구 경로를 먼저 확보한다. 이 업데이트는 자동 기록 스크립트나 파티션 생성 명령을 제공하지 않는다.

로더가 이미 맞게 설치되고 iOS 26 루트·HotMetal2 설정이 준비된 경우에만 RAM 커널 패키지를 만든다.

```sh
python3 xnuloader/mkpayload.py -o ios26/out/payload.bin \
  --cmdline "$(cat ios26/profiles/diagnostic-0166.txt)" kernel=/path/to/kernel.development.sweet
fastboot stage ios26/out/payload.bin
fastboot oem run
```

이 `fastboot`는 삼성 기본 다운로드 모드가 아니라 XNULOADER가 제공하는 명령이다. iOS 16의 `xl ramdisk` 절차와 혼동하지 않는다. 기존 로더는 현대 ABI에서도 인자를 608바이트로 제한하므로, 자동 추가되는 약 44바이트도 고려해야 한다. 진단 인자 180초는 정상 종료 시간을 요청하는 것이며 패닉·교착 시 복귀를 보장하지 않는다.

`fastboot oem stop` 후 로그에서 `hfs unmount initiated`, `vfs_unmountall(system) end`, `done`을 확인하고 나서 로더를 재시작한다. 실행 중 HFS를 강제로 리셋하지 않는다. 재시작 후 Mac에서 로더 USB가 사라지면 케이블 재연결이 필요할 수 있다.

## 기기별 제약과 라이선스

UFS 프록시는 이 시험 기기의 `darwin` 파티션 배치와 앞 28GiB 쓰기 범위를 엄격히 검사한다. 다른 S20의 GPT가 다르면 수정 없이 동작하지 않으며, 확인 없이 범위 검사나 쓰기 제한을 없애면 안 된다. ABL/XBL/TZ/modem/persist/GPT를 이 포트 때문에 덮어쓰지 않는다.

Apple 공개 XNU/HFS/libpthread 등은 각 파일의 APSL·기타 원래 고지를 유지한다. BearSSL은 동봉된 라이선스를 따른다. HotMetal2/bridge 등은 각 파일과 `phone/metal2/bridge/LICENSE`의 고지를 따른다. 기준 포트: [IOS-26-Hot](https://github.com/nithinyadavamaraboina-online/IOS-26-Hot), [HackiOS](https://github.com/oosexgang/hackios-xnu-userland). 파일 저작권을 이 저장소 소유자의 것으로 바꾸지 않았다.
