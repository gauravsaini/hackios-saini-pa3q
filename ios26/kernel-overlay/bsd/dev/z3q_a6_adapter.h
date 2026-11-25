/* z3q A650 hardware backend behind the existing NativeAdreno v2 API. */
extern bool z3q_gpu_board(void);
extern bool redwood_gpu_ready(void);
extern bool redwood_gpu_map(uint64_t,uint64_t,bool);
extern void redwood_gpu_mapped(void);
extern void z3q_gpu_tlb_flush(void);
extern void redwood_gpu_unmap(uint64_t,uint64_t);
extern uint32_t redwood_gpu_submit(const uint64_t *,const uint32_t *,uint32_t);
extern bool redwood_gpu_done(uint32_t);
extern bool redwood_gpu_recover(void);
extern uint32_t z3q_gpu_fence_read(void);
extern void z3q_gpu_fence_force(uint32_t);
extern uint64_t z3q_gpu_timestamp(void);
extern uint64_t z3q_gpu_submit_time(uint32_t);
extern uint32_t z3q_gpu_fault(uint64_t *,uint32_t *);
extern void z3q_gpu_program_gmem(void);
static int z3q_a6_power_up(struct a6_gpu *g) {
 if (z3q_gpu_board()) { if (!redwood_gpu_ready()) return -1; z3q_gpu_program_gmem(); return 0; }
 return a6_power_up(g);
}
static void z3q_a6_unmap_high(struct a6_gpu *g) {
 if (z3q_gpu_board()) { return; }
 a6_unmap_high(g);
}
static int z3q_a6_map_pages(struct a6_gpu *g,uint64_t va,const uint64_t *pages,uint32_t n,uint32_t ps) {
 if (z3q_gpu_board()) { if (ps<4096 || (ps&4095)) return -1; for (uint32_t i=0;i<n;i++) for(uint32_t o=0;o<ps;o+=4096) if(!redwood_gpu_map(va+(uint64_t)i*ps+o,pages[i]+o,false)) return -1; return 0; }
 return a6_map_pages(g,va,pages,n,ps);
}
static void z3q_a6_tlb_flush(const struct a6_gpu *g) {
 if (z3q_gpu_board()) { z3q_gpu_tlb_flush(); return; }
 a6_tlb_flush(g);
}
static void z3q_a6_unmap(struct a6_gpu *g,uint64_t va,uint64_t bytes) {
 if (z3q_gpu_board()) { redwood_gpu_unmap(va,bytes); return; }
 a6_unmap(g,va,bytes);
}
static uint32_t z3q_a6_submit_ibs_async(struct a6_gpu *g,const uint64_t *va,const uint32_t *dw,unsigned n,unsigned timeout) {
 if (z3q_gpu_board()) { uint32_t f=redwood_gpu_submit(va,dw,n); if(f)g->fence=f; return f; }
 return a6_submit_ibs_async(g,va,dw,n,timeout);
}
static uint32_t z3q_a6_submit_ib_async(struct a6_gpu *g,uint64_t va,uint32_t dw,unsigned timeout) {
 if (z3q_gpu_board()) { uint32_t f=redwood_gpu_submit(&va,&dw,1); if(f)g->fence=f; return f; }
 return a6_submit_ib_async(g,va,dw,timeout);
}
static int z3q_a6_submit_ib(struct a6_gpu *g,uint64_t va,uint32_t dw,unsigned timeout) {
 if (z3q_gpu_board()) { uint32_t f=redwood_gpu_submit(&va,&dw,1); if(!f)return -1; g->fence=f; for(unsigned i=0;i<timeout;i++) { if(redwood_gpu_done(f))return 0; a6_delay_ms(1); } return redwood_gpu_done(f)?0:-1; }
 return a6_submit_ib(g,va,dw,timeout);
}
static bool z3q_a6_fence_done(const struct a6_gpu *g,uint32_t f) {
 if (z3q_gpu_board()) { return redwood_gpu_done(f); }
 return a6_fence_done(g,f);
}
static uint32_t z3q_a6_fence_read(const struct a6_gpu *g) {
 if (z3q_gpu_board()) { return z3q_gpu_fence_read(); }
 return a6_fence_read(g);
}
static uint64_t z3q_a6_submit_time(const struct a6_gpu *g,uint32_t f) {
 if (z3q_gpu_board()) { return z3q_gpu_submit_time(f); }
 return a6_submit_time(g,f);
}
static uint64_t z3q_a6_timestamp(const struct a6_gpu *g) {
 if (z3q_gpu_board()) { return z3q_gpu_timestamp(); }
 return a6_timestamp(g);
}
static uint32_t z3q_a6_fault_status(const struct a6_gpu *g,uint64_t *far,uint32_t *syn) {
 if (z3q_gpu_board()) { return z3q_gpu_fault(far,syn); }
 return a6_fault_status(g,far,syn);
}
static int z3q_a6_recover(struct a6_gpu *g) {
 if (z3q_gpu_board()) { return redwood_gpu_recover()?0:-1; }
 return a6_recover(g);
}
static void z3q_a6_fence_force(struct a6_gpu *g) {
 if (z3q_gpu_board()) { z3q_gpu_fence_force(g->fence); return; }
 a6_fence_force(g);
}

#define a6_power_up z3q_a6_power_up
#define a6_unmap_high z3q_a6_unmap_high
#define a6_map_pages z3q_a6_map_pages
#define a6_tlb_flush z3q_a6_tlb_flush
#define a6_unmap z3q_a6_unmap
#define a6_submit_ibs_async z3q_a6_submit_ibs_async
#define a6_submit_ib_async z3q_a6_submit_ib_async
#define a6_submit_ib z3q_a6_submit_ib
#define a6_fence_done z3q_a6_fence_done
#define a6_fence_read z3q_a6_fence_read
#define a6_submit_time z3q_a6_submit_time
#define a6_timestamp z3q_a6_timestamp
#define a6_fault_status z3q_a6_fault_status
#define a6_recover z3q_a6_recover
#define a6_fence_force z3q_a6_fence_force
