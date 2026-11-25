typedef unsigned short uint16_t; typedef unsigned int uint32_t; typedef unsigned long long uint64_t;
#define BOOT_LINE_LENGTH 608
struct boot_video {
	uint64_t v_baseAddr, v_display, v_rowBytes, v_width, v_height, v_depth;
};
struct boot_args {
	uint16_t revision;
	uint16_t version;
	uint64_t virtBase;
	uint64_t physBase;
	uint64_t memSize;
	uint64_t topOfKernelData;
	struct boot_video video;
	uint32_t machineType;
	uint64_t deviceTreeP;
	uint32_t deviceTreeLength;
	char commandLine[BOOT_LINE_LENGTH];
	uint64_t bootFlags;
	uint64_t memSizeActual;
};
struct boot_args_26 {
	uint16_t revision;
	uint16_t version;
	uint64_t virtBase;
	uint64_t physBase;
	uint64_t memSize;
	uint64_t topOfKernelData;
	struct boot_video video;
	uint32_t machineType;
	uint64_t deviceTreeP;
	uint32_t deviceTreeLength;
	char commandLine[1024];
	uint64_t bootFlags;
	uint64_t memSizeActual;
};
_Static_assert(__builtin_offsetof(struct boot_args_26, commandLine)==__builtin_offsetof(struct boot_args, commandLine), "common prefix");
_Static_assert(__builtin_offsetof(struct boot_args_26, bootFlags)==__builtin_offsetof(struct boot_args, bootFlags)+416, "flags offset");
_Static_assert(__builtin_offsetof(struct boot_args_26, memSizeActual)==__builtin_offsetof(struct boot_args, memSizeActual)+416, "RAM offset");
_Static_assert(sizeof(struct boot_args_26)<16384, "boot args page overflow");
struct boot_args legacy; struct boot_args_26 modern;
