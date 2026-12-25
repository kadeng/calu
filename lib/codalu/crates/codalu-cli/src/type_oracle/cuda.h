// Stands in for the CUDA headers, so that clangd knows what names mean without the CUDA SDK.
// It has the attributes, the built-in variables and the types that most kernels use, and no
// functions of the library. A name that is missing here stays undecided.
#pragma once
#include <cmath>
#include <cstddef>
#include <cstdint>

#define __host__ __attribute__((host))
#define __device__ __attribute__((device))
#define __global__ __attribute__((global))
#define __shared__ __attribute__((shared))
#define __constant__ __attribute__((constant))
#define __managed__ __attribute__((managed))
#define __grid_constant__
#define __forceinline__ __inline__ __attribute__((always_inline))
#define __noinline__ __attribute__((noinline))
#define __launch_bounds__(...) __attribute__((launch_bounds(__VA_ARGS__)))
#define __align__(n) __attribute__((aligned(n)))

#define VECTORS(T, B) \
  struct B##1 { T x; }; struct B##2 { T x, y; }; \
  struct B##3 { T x, y, z; }; struct B##4 { T x, y, z, w; }; \
  __host__ __device__ B##2 make_##B##2(T, T); \
  __host__ __device__ B##3 make_##B##3(T, T, T); \
  __host__ __device__ B##4 make_##B##4(T, T, T, T);
VECTORS(char, char) VECTORS(unsigned char, uchar)
VECTORS(short, short) VECTORS(unsigned short, ushort)
VECTORS(int, int) VECTORS(unsigned, uint)
VECTORS(long, long) VECTORS(unsigned long, ulong)
VECTORS(long long, longlong) VECTORS(unsigned long long, ulonglong)
VECTORS(float, float) VECTORS(double, double)

struct dim3 {
  unsigned x, y, z;
  __host__ __device__ dim3(unsigned x = 1, unsigned y = 1, unsigned z = 1);
};
extern const __device__ uint3 threadIdx, blockIdx;
extern const __device__ dim3 blockDim, gridDim;
extern const __device__ int warpSize;

#define SMALL_FLOAT(N) \
  struct N { \
    __host__ __device__ N(); __host__ __device__ N(float); \
    __host__ __device__ operator float() const; \
  };
SMALL_FLOAT(__half) SMALL_FLOAT(__nv_bfloat16) SMALL_FLOAT(__nv_fp8_e4m3) SMALL_FLOAT(__nv_fp8_e5m2)
struct __half2 { __half x, y; };
struct __nv_bfloat162 { __nv_bfloat16 x, y; };
typedef __half half;
typedef __half2 half2;

typedef enum { cudaSuccess } cudaError_t;
typedef struct CUstream_st *cudaStream_t;
typedef struct CUevent_st *cudaEvent_t;
// The compiler looks for these two when it reads `kernel<<<grid, block>>>(...)`.
extern "C" int cudaConfigureCall(dim3, dim3, size_t = 0, cudaStream_t = 0);
extern "C" int __cudaPushCallConfiguration(dim3, dim3, size_t = 0, cudaStream_t = 0);
extern "C" cudaError_t cudaLaunchKernel(const void *, dim3, dim3, void **, size_t, cudaStream_t);
