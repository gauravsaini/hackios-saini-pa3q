#ifndef _OS_FIREHOSE_BUFFER_PRIVATE_H_
#define _OS_FIREHOSE_BUFFER_PRIVATE_H_

#include <stdbool.h>
#include <stdint.h>
#include <mach/vm_types.h>
#include <firehose/firehose_types_private.h>

struct firehose_buffer_range_s {
    uint16_t fbr_offset;
    uint16_t fbr_length;
};

/* Keep this compatibility surface in sync with libdispatch-1542.100.32.
 * The boot chunk belongs at the end of the buffer, never over its header. */
extern uint8_t __firehose_buffer_kernel_chunk_count;
extern uint8_t __firehose_num_kernel_io_pages;
#define FIREHOSE_BUFFER_KERNEL_MIN_CHUNK_COUNT 16
#define FIREHOSE_BUFFER_KERNEL_MAX_CHUNK_COUNT 64
#define FIREHOSE_BUFFER_KERNEL_CHUNK_COUNT __firehose_buffer_kernel_chunk_count
#define FIREHOSE_BUFFER_KERNEL_DEFAULT_CHUNK_COUNT FIREHOSE_BUFFER_KERNEL_MIN_CHUNK_COUNT
#define FIREHOSE_BUFFER_KERNEL_DEFAULT_IO_PAGES 8

__BEGIN_DECLS

firehose_tracepoint_t __firehose_buffer_tracepoint_reserve(uint64_t timestamp,
    firehose_stream_t stream,
    uint16_t pub_size,
    uint16_t priv_size,
    uint8_t **priv_data_out);

void __firehose_buffer_tracepoint_flush(firehose_tracepoint_t ft,
    firehose_tracepoint_id_u ftid);

void __firehose_buffer_push_to_logd(firehose_buffer_t fb, bool for_io);
void __firehose_allocate(vm_offset_t *addr, vm_size_t size);
void __firehose_critical_region_enter(void);
void __firehose_critical_region_leave(void);

int __firehose_kernel_configuration_valid(uint8_t chunk_count, uint8_t io_pages);
firehose_buffer_t __firehose_buffer_create(size_t *size);
bool __firehose_merge_updates(firehose_push_reply_t reply);

__END_DECLS

#endif /* _OS_FIREHOSE_BUFFER_PRIVATE_H */
