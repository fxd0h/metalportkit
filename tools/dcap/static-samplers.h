// static-samplers.h - the static samplers of a converted program (dcap.h and dcap-replay.m).
// They are not in the bound sampler heap: a word of the top-level arguments points at a table of 24-byte entries {sampler resource id, 0, lod
// bias's bits}, one per static sampler, in the root signature's order. The ids are those of the process that made them.
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdint.h>
#include <string.h>

// Where the converter's reflection (the JSON in a VMIR file) puts the table: byte offset in the top-level arguments and the entries the program uses.
// 0 if the file is no VMIR or the program has no such table.
static int dcap_static_layout(NSData *vmir, long *offset, long *count)
{
    uint32_t h[4];
    if (vmir.length < 16) return 0;
    memcpy(h, vmir.bytes, 16);
    if (h[0] != 0x564D4952u || 16ull + h[1] + h[2] > vmir.length) return 0;
    NSDictionary *r = [NSJSONSerialization JSONObjectWithData:[vmir subdataWithRange:NSMakeRange(16 + h[1], h[2])] options:0 error:nil];
    if (![r isKindOfClass:[NSDictionary class]]) return 0;
    long at = 0;
    for (NSDictionary *e in r[@"TopLevelArgumentBuffer"]) {
        if ([e[@"Type"] isEqual:@"Table"] && [e[@"Slot"] unsignedLongLongValue] == 0xffffffffu && [e[@"Space"] unsignedLongLongValue] == 0xffffffffu) {
            long n = 0;
            for (NSDictionary *u in r[@"UsedResources"])
                if ([u[@"bindingIndex"] longValue] == at && [u[@"tableStartIndex"] unsignedLongLongValue] != 0xffffffffu)
                    n = MAX(n, [u[@"tableStartIndex"] longValue] + MAX(1, [u[@"tableLength"] longValue]));
            *offset = [e[@"EltOffset"] longValue]; *count = n;
            return n > 0;
        }
        at++;
    }
    return 0;
}

// The root signature of a DXIL container (part RTS0): its static samplers as the 13 fields of dcap_note_sampler, `bias` their lod bias as float bits,
// `offset` the byte at which the table's address follows its parameters. nil if the container has no root signature or one that this does not read.
static NSArray<NSArray<NSNumber *> *> *dcap_root_samplers(NSData *dxil, NSMutableArray<NSNumber *> *bias, long *offset)
{
    const uint8_t *p = dxil.bytes; const uint64_t len = dxil.length;
    #define RD(o) ({ uint32_t v_ = 0; uint64_t o_ = (o); if (o_ + 4 > len) return nil; memcpy(&v_, p + o_, 4); v_; })
    if (len < 32 || memcmp(p, "DXBC", 4)) return nil;
    uint64_t rs = 0;
    for (uint32_t k = 0, n = RD(28); k < n && k < 64; k++) { uint64_t o = RD(32 + 4 * k); if (o + 8 <= len && !memcmp(p + o, "RTS0", 4)) rs = o + 8; }
    if (!rs) return nil;
    uint32_t version = RD(rs), np = RD(rs + 4), pa = RD(rs + 8), ns = RD(rs + 12), sa = RD(rs + 16);
    if ((version != 1 && version != 2) || ns > 2048 || np > 64) return nil;
    long at = 0;
    for (uint32_t k = 0; k < np; k++) {
        uint32_t type = RD(rs + pa + 12 * k);
        if (type == 1) at += 4 * (long)RD(rs + RD(rs + pa + 12 * k + 8) + 8);   // 32-bit constants, inline
        else at = ((at + 7) & ~7l) + 8;                                        // a table's or a view's address
    }
    *offset = (at + 7) & ~7l;
    NSMutableArray *all = [NSMutableArray new];
    for (uint32_t k = 0; k < ns; k++) {
        uint32_t w[13]; for (int i = 0; i < 13; i++) w[i] = RD(rs + sa + 52ull * k + 4 * i);
        uint32_t f = w[0], kind = f >> 7 & 3; int an = f >> 6 & 1;
        #define ADDR(m) ((m) == 1 ? MTLSamplerAddressModeRepeat : (m) == 2 ? MTLSamplerAddressModeMirrorRepeat : (m) == 4 ? MTLSamplerAddressModeClampToBorderColor : \
                         (m) == 5 ? MTLSamplerAddressModeMirrorClampToEdge : MTLSamplerAddressModeClampToEdge)
        [all addObject:@[@(an ? 1 : f >> 4 & 1), @(an ? 1 : f >> 2 & 1), @(1 + (f & 1)), @(ADDR(w[1])), @(ADDR(w[2])), @(ADDR(w[3])),
                         @(kind == 1 && w[6] >= 1 && w[6] <= 8 ? w[6] - 1 : 0), @(kind == 2 ? 1 : kind == 3 ? 2 : 0), @(an ? MAX(1u, MIN(16u, w[5])) : 1u),
                         @(w[8]), @(w[9]), @(w[7] == 1 || w[7] == 3 ? 1 : w[7] == 2 || w[7] == 4 ? 2 : 0), @1]];
        [bias addObject:@(w[4])];
    }
    #undef ADDR
    #undef RD
    return all;
}
