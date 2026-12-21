// SPDX-FileCopyrightText: 2026 Interior Blender
//
// SPDX-License-Identifier: GPL-2.0-or-later

// The importer deliberately keeps this ABI small.  It accelerates the two
// measured hot path: reducing a calculated ProOptimizer triangle mesh. MAX
// decoding, container I/O and Blender RNA access remain Python, outside this
// library.

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <cmath>
#include <limits>
#include <map>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "meshoptimizer.h"

#if defined(_WIN32)
#  define MAXASSET_EXPORT extern "C" __declspec(dllexport)
#else
#  define MAXASSET_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace {

constexpr std::uint32_t kNativeAbi = 2;

struct Partition {
  std::uint32_t material = 0;
  std::uint32_t smoothing = 0;
  std::size_t attribute_count = 0;
  std::vector<float> positions;
  std::vector<float> attributes;
  std::vector<std::uint32_t> original_vertices;
  std::vector<std::uint32_t> indices;
  std::unordered_map<std::uint64_t, std::uint32_t> lookup;
  std::unordered_set<std::uint32_t> unique_original_vertices;
};

struct PartitionResult {
  const Partition* partition = nullptr;
  std::vector<std::uint32_t> indices;
  float error = 0.0f;
};

struct NativeMeshResult {
  std::vector<float> positions;
  std::vector<std::uint32_t> indices;
  std::vector<std::uint32_t> materials;
  std::vector<std::uint32_t> smoothing;
  // Layer-major: [layer][output corner][u, v].
  std::vector<float> uvs;
  std::uint32_t uv_layer_count = 0;
  float error = 0.0f;
};

std::uint64_t hash_mix(std::uint64_t hash, std::uint32_t value) noexcept {
  hash ^= value;
  hash *= UINT64_C(1099511628211);
  return hash;
}

bool split_vertex_matches(
    const Partition& partition,
    std::uint32_t split_index,
    std::uint32_t original_vertex,
    const float* uv_data,
    std::uint64_t loop_count,
    std::uint32_t uv_layer_count,
    std::uint32_t loop_index) noexcept {
  if (partition.original_vertices[split_index] != original_vertex) {
    return false;
  }
  for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
    const std::size_t source =
        (static_cast<std::size_t>(layer) * loop_count + loop_index) * 2;
    const std::size_t target =
        static_cast<std::size_t>(split_index) * partition.attribute_count +
        static_cast<std::size_t>(layer) * 2;
    std::uint32_t source_u = 0;
    std::uint32_t source_v = 0;
    std::uint32_t target_u = 0;
    std::uint32_t target_v = 0;
    std::memcpy(&source_u, uv_data + source, sizeof(source_u));
    std::memcpy(&source_v, uv_data + source + 1, sizeof(source_v));
    std::memcpy(&target_u, partition.attributes.data() + target,
                sizeof(target_u));
    std::memcpy(&target_v, partition.attributes.data() + target + 1,
                sizeof(target_v));
    if (source_u != target_u || source_v != target_v) {
      return false;
    }
  }
  return true;
}

std::uint32_t find_or_add_split_vertex(
    Partition& partition,
    std::uint32_t original_vertex,
    std::uint32_t loop_index,
    const float* source_positions,
    const float* uv_data,
    std::uint64_t loop_count,
    std::uint32_t uv_layer_count) {
  std::uint64_t hash = UINT64_C(1469598103934665603);
  hash = hash_mix(hash, original_vertex);
  for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
    const std::size_t source =
        (static_cast<std::size_t>(layer) * loop_count + loop_index) * 2;
    std::uint32_t u = 0;
    std::uint32_t v = 0;
    std::memcpy(&u, uv_data + source, sizeof(u));
    std::memcpy(&v, uv_data + source + 1, sizeof(v));
    hash = hash_mix(hash, u);
    hash = hash_mix(hash, v);
  }
  for (;;) {
    const auto found = partition.lookup.find(hash);
    if (found == partition.lookup.end()) {
      const std::uint32_t split_index = static_cast<std::uint32_t>(
          partition.original_vertices.size());
      partition.lookup.emplace(hash, split_index);
      partition.original_vertices.push_back(original_vertex);
      partition.unique_original_vertices.insert(original_vertex);
      const std::size_t position = static_cast<std::size_t>(original_vertex) * 3;
      partition.positions.insert(
          partition.positions.end(), source_positions + position,
          source_positions + position + 3);
      for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
        const std::size_t source =
            (static_cast<std::size_t>(layer) * loop_count + loop_index) * 2;
        partition.attributes.push_back(uv_data[source]);
        partition.attributes.push_back(uv_data[source + 1]);
      }
      return split_index;
    }
    if (split_vertex_matches(
            partition, found->second, original_vertex, uv_data, loop_count,
            uv_layer_count, loop_index)) {
      return found->second;
    }
    // Resolve a true 64-bit hash collision without weakening exact UV seams.
    hash = hash_mix(hash, UINT32_C(0x9E3779B9));
  }
}

std::uint64_t referenced_original_count(
    const Partition& partition,
    const std::vector<std::uint32_t>& indices) {
  std::unordered_set<std::uint32_t> referenced;
  referenced.reserve(indices.size() / 3);
  for (std::uint32_t split_vertex : indices) {
    referenced.insert(partition.original_vertices[split_vertex]);
  }
  return referenced.size();
}

PartitionResult simplify_partition(
    const Partition& partition,
    std::uint64_t target_vertices,
    std::uint32_t options) {
  PartitionResult answer;
  answer.partition = &partition;
  const std::uint64_t source_vertices =
      partition.unique_original_vertices.size();
  if (target_vertices >= source_vertices || partition.indices.size() <= 3) {
    answer.indices = partition.indices;
    return answer;
  }
  target_vertices = std::max<std::uint64_t>(3, target_vertices);
  std::size_t target_indices = static_cast<std::size_t>(
      partition.indices.size() * target_vertices /
      std::max<std::uint64_t>(1, source_vertices));
  target_indices = std::max<std::size_t>(3, target_indices / 3 * 3);
  std::vector<std::uint32_t> candidate(partition.indices.size());
  std::uint64_t best_delta = std::numeric_limits<std::uint64_t>::max();
  const std::size_t split_vertex_count =
      partition.original_vertices.size();
  std::vector<float> weights(partition.attribute_count, 1.0f);

  for (int attempt = 0; attempt < 4; ++attempt) {
    float result_error = 0.0f;
    const std::size_t result_count =
        partition.attribute_count == 0
            ? meshopt_simplify(
                  candidate.data(), partition.indices.data(),
                  partition.indices.size(), partition.positions.data(),
                  split_vertex_count, 3 * sizeof(float), target_indices,
                  1.0f, options, &result_error)
            : meshopt_simplifyWithAttributes(
                  candidate.data(), partition.indices.data(),
                  partition.indices.size(), partition.positions.data(),
                  split_vertex_count, 3 * sizeof(float),
                  partition.attributes.data(),
                  partition.attribute_count * sizeof(float), weights.data(),
                  partition.attribute_count, nullptr, target_indices, 1.0f,
                  options, &result_error);
    std::vector<std::uint32_t> current(
        candidate.begin(), candidate.begin() + result_count);
    const std::uint64_t achieved =
        referenced_original_count(partition, current);
    const std::uint64_t delta =
        achieved > target_vertices
            ? achieved - target_vertices
            : target_vertices - achieved;
    if (delta < best_delta) {
      answer.indices.swap(current);
      answer.error = result_error;
      best_delta = delta;
    }
    if (delta <= std::max<std::uint64_t>(2, target_vertices / 100) ||
        achieved == 0) {
      break;
    }
    std::size_t corrected = static_cast<std::size_t>(
        static_cast<long double>(target_indices) * target_vertices / achieved);
    corrected = std::max<std::size_t>(3, corrected / 3 * 3);
    corrected = std::min(corrected, partition.indices.size());
    if (corrected == target_indices) {
      corrected = target_indices > 3 ? target_indices - 3 : 3;
    }
    target_indices = corrected;
  }
  return answer;
}

NativeMeshResult combine_partitions(
    const float* source_positions,
    std::uint64_t source_vertex_count,
    const std::vector<PartitionResult>& parts,
    std::uint32_t uv_layer_count) {
  NativeMeshResult result;
  result.uv_layer_count = uv_layer_count;
  std::vector<std::uint32_t> vertex_remap(
      static_cast<std::size_t>(source_vertex_count), UINT32_MAX);
  std::vector<float> loop_uvs;
  float maximum_error = 0.0f;

  for (const PartitionResult& part_result : parts) {
    const Partition& part = *part_result.partition;
    maximum_error = std::max(maximum_error, part_result.error);
    for (std::size_t triangle = 0;
         triangle + 2 < part_result.indices.size(); triangle += 3) {
      std::uint32_t mapped[3]{};
      std::uint32_t original[3]{};
      for (std::size_t corner = 0; corner < 3; ++corner) {
        const std::uint32_t split = part_result.indices[triangle + corner];
        original[corner] = part.original_vertices[split];
        std::uint32_t& destination = vertex_remap[original[corner]];
        if (destination == UINT32_MAX) {
          destination = static_cast<std::uint32_t>(result.positions.size() / 3);
          const std::size_t source =
              static_cast<std::size_t>(original[corner]) * 3;
          result.positions.insert(
              result.positions.end(), source_positions + source,
              source_positions + source + 3);
        }
        mapped[corner] = destination;
      }
      if (mapped[0] == mapped[1] || mapped[1] == mapped[2] ||
          mapped[0] == mapped[2]) {
        continue;
      }
      for (std::size_t corner = 0; corner < 3; ++corner) {
        const std::uint32_t split = part_result.indices[triangle + corner];
        result.indices.push_back(mapped[corner]);
        for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
          const std::size_t source =
              static_cast<std::size_t>(split) * part.attribute_count +
              static_cast<std::size_t>(layer) * 2;
          loop_uvs.push_back(part.attributes[source]);
          loop_uvs.push_back(part.attributes[source + 1]);
        }
      }
      result.materials.push_back(part.material);
      result.smoothing.push_back(part.smoothing);
    }
  }
  result.error = maximum_error;

  const std::size_t corner_count = result.indices.size();
  result.uvs.resize(
      static_cast<std::size_t>(uv_layer_count) * corner_count * 2);
  for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
    for (std::size_t corner = 0; corner < corner_count; ++corner) {
      const std::size_t source =
          (corner * uv_layer_count + layer) * 2;
      const std::size_t destination =
          (static_cast<std::size_t>(layer) * corner_count + corner) * 2;
      result.uvs[destination] = loop_uvs[source];
      result.uvs[destination + 1] = loop_uvs[source + 1];
    }
  }
  return result;
}

}  // namespace

MAXASSET_EXPORT std::uint32_t maxasset_native_abi() noexcept {
  return kNativeAbi;
}

MAXASSET_EXPORT std::int32_t maxasset_simplify_triangles(
    const float* positions,
    std::uint64_t vertex_count,
    const std::uint32_t* indices,
    std::uint64_t index_count,
    std::uint64_t target_vertex_count,
    std::uint32_t options,
    std::uint32_t* output_indices,
    std::uint64_t output_capacity,
    std::uint64_t* output_index_count,
    std::uint64_t* output_vertex_count,
    float* output_error) noexcept {
  if (output_index_count == nullptr || output_vertex_count == nullptr ||
      output_error == nullptr) {
    return 1;
  }
  *output_index_count = 0;
  *output_vertex_count = 0;
  *output_error = 0.0f;
  if (positions == nullptr || indices == nullptr || output_indices == nullptr ||
      vertex_count < 3 || vertex_count > UINT32_MAX || index_count < 3 ||
      index_count % 3 != 0 || index_count > output_capacity ||
      target_vertex_count < 3 || target_vertex_count >= vertex_count) {
    return 1;
  }

  try {
    std::size_t target_indices = static_cast<std::size_t>(
        index_count * target_vertex_count / vertex_count);
    target_indices = std::max<std::size_t>(3, target_indices / 3 * 3);
    std::vector<unsigned int> candidate(static_cast<std::size_t>(index_count));
    std::vector<unsigned int> best;
    std::uint64_t best_vertices = vertex_count;
    float best_error = 0.0f;
    std::uint64_t best_delta = std::numeric_limits<std::uint64_t>::max();

    for (int attempt = 0; attempt < 4; ++attempt) {
      float result_error = 0.0f;
      const std::size_t result_count = meshopt_simplify(
          candidate.data(), indices, static_cast<std::size_t>(index_count),
          positions, static_cast<std::size_t>(vertex_count), 3 * sizeof(float),
          target_indices, 1.0f, options, &result_error);
      std::vector<std::uint8_t> referenced(
          static_cast<std::size_t>(vertex_count), 0);
      std::uint64_t referenced_count = 0;
      for (std::size_t index = 0; index < result_count; ++index) {
        const unsigned int vertex = candidate[index];
        if (vertex >= vertex_count) {
          return 2;
        }
        if (referenced[vertex] == 0) {
          referenced[vertex] = 1;
          ++referenced_count;
        }
      }
      const std::uint64_t delta =
          referenced_count > target_vertex_count
              ? referenced_count - target_vertex_count
              : target_vertex_count - referenced_count;
      if (delta < best_delta) {
        best.assign(candidate.begin(), candidate.begin() + result_count);
        best_vertices = referenced_count;
        best_error = result_error;
        best_delta = delta;
      }
      if (delta <= std::max<std::uint64_t>(2, target_vertex_count / 100)) {
        break;
      }
      if (referenced_count == 0) {
        break;
      }
      std::size_t corrected = static_cast<std::size_t>(
          static_cast<long double>(target_indices) *
          static_cast<long double>(target_vertex_count) /
          static_cast<long double>(referenced_count));
      corrected = std::max<std::size_t>(3, corrected / 3 * 3);
      corrected = std::min<std::size_t>(
          corrected, static_cast<std::size_t>(index_count));
      if (corrected == target_indices) {
        corrected = target_indices > 3 ? target_indices - 3 : 3;
      }
      target_indices = corrected;
    }

    if (best.empty() || best.size() > output_capacity) {
      return 3;
    }
    std::memcpy(output_indices, best.data(),
                best.size() * sizeof(unsigned int));
    *output_index_count = best.size();
    *output_vertex_count = best_vertices;
    *output_error = best_error;
    return 0;
  } catch (...) {
    return 4;
  }
}

MAXASSET_EXPORT void* maxasset_prooptimizer_create(
    const float* positions,
    std::uint64_t vertex_count,
    const std::uint32_t* triangle_vertices,
    const std::uint32_t* triangle_loops,
    const std::uint32_t* triangle_polygons,
    std::uint64_t triangle_count,
    const std::uint32_t* polygon_materials,
    const std::uint32_t* polygon_smoothing,
    std::uint64_t polygon_count,
    const float* uv_data,
    std::uint32_t uv_layer_count,
    std::uint64_t loop_count,
    std::uint64_t target_vertex_count,
    std::uint32_t options,
    std::int32_t* status) noexcept {
  if (status == nullptr) {
    return nullptr;
  }
  *status = 1;
  if (positions == nullptr || triangle_vertices == nullptr ||
      triangle_loops == nullptr || triangle_polygons == nullptr ||
      polygon_materials == nullptr || polygon_smoothing == nullptr ||
      vertex_count < 3 || vertex_count > UINT32_MAX || triangle_count == 0 ||
      polygon_count == 0 || target_vertex_count < 3 ||
      target_vertex_count >= vertex_count || uv_layer_count > 16 ||
      (uv_layer_count != 0 && (uv_data == nullptr || loop_count == 0))) {
    return nullptr;
  }

  try {
    std::map<std::uint64_t, Partition> partitions;
    for (std::uint64_t triangle = 0; triangle < triangle_count; ++triangle) {
      const std::uint32_t polygon = triangle_polygons[triangle];
      if (polygon >= polygon_count) {
        *status = 2;
        return nullptr;
      }
      const std::uint32_t material = polygon_materials[polygon];
      const std::uint32_t smoothing = polygon_smoothing[polygon];
      const std::uint64_t key =
          (static_cast<std::uint64_t>(material) << 32) | smoothing;
      Partition& partition = partitions[key];
      partition.material = material;
      partition.smoothing = smoothing;
      partition.attribute_count = static_cast<std::size_t>(uv_layer_count) * 2;
      for (std::uint32_t corner = 0; corner < 3; ++corner) {
        const std::size_t index = static_cast<std::size_t>(triangle) * 3 + corner;
        const std::uint32_t vertex = triangle_vertices[index];
        const std::uint32_t loop = triangle_loops[index];
        if (vertex >= vertex_count || loop >= loop_count) {
          *status = 3;
          return nullptr;
        }
        if (uv_layer_count != 0) {
          for (std::uint32_t layer = 0; layer < uv_layer_count; ++layer) {
            const std::size_t uv_index =
                (static_cast<std::size_t>(layer) * loop_count + loop) * 2;
            if (!std::isfinite(uv_data[uv_index]) ||
                !std::isfinite(uv_data[uv_index + 1])) {
              *status = 4;
              return nullptr;
            }
          }
        }
        partition.indices.push_back(find_or_add_split_vertex(
            partition, vertex, loop, positions, uv_data, loop_count,
            uv_layer_count));
      }
    }

    const long double requested_fraction =
        static_cast<long double>(target_vertex_count) / vertex_count;
    long double scale = requested_fraction;
    NativeMeshResult best;
    std::uint64_t best_delta = std::numeric_limits<std::uint64_t>::max();

    for (int global_attempt = 0; global_attempt < 3; ++global_attempt) {
      std::vector<PartitionResult> simplified;
      simplified.reserve(partitions.size());
      for (const auto& entry : partitions) {
        const Partition& partition = entry.second;
        const std::uint64_t source =
            partition.unique_original_vertices.size();
        const std::uint64_t desired = std::max<std::uint64_t>(
            3, static_cast<std::uint64_t>(std::llround(source * scale)));
        simplified.push_back(simplify_partition(
            partition, std::min(desired, source), options));
      }
      NativeMeshResult current = combine_partitions(
          positions, vertex_count, simplified, uv_layer_count);
      const std::uint64_t achieved = current.positions.size() / 3;
      const std::uint64_t delta =
          achieved > target_vertex_count
              ? achieved - target_vertex_count
              : target_vertex_count - achieved;
      if (delta < best_delta) {
        best = std::move(current);
        best_delta = delta;
      }
      if (delta <= std::max<std::uint64_t>(2, target_vertex_count / 100) ||
          achieved == 0) {
        break;
      }
      scale *= static_cast<long double>(target_vertex_count) / achieved;
      scale = std::max<long double>(0.001L, std::min<long double>(1.0L, scale));
    }
    if (best.positions.empty() || best.indices.empty()) {
      *status = 5;
      return nullptr;
    }
    *status = 0;
    return new NativeMeshResult(std::move(best));
  } catch (...) {
    *status = 6;
    return nullptr;
  }
}

MAXASSET_EXPORT std::int32_t maxasset_prooptimizer_counts(
    const void* handle,
    std::uint64_t* vertex_count,
    std::uint64_t* index_count,
    std::uint64_t* triangle_count,
    std::uint32_t* uv_layer_count,
    float* error) noexcept {
  if (handle == nullptr || vertex_count == nullptr || index_count == nullptr ||
      triangle_count == nullptr || uv_layer_count == nullptr ||
      error == nullptr) {
    return 1;
  }
  const auto& result = *static_cast<const NativeMeshResult*>(handle);
  *vertex_count = result.positions.size() / 3;
  *index_count = result.indices.size();
  *triangle_count = result.materials.size();
  *uv_layer_count = result.uv_layer_count;
  *error = result.error;
  return 0;
}

MAXASSET_EXPORT std::int32_t maxasset_prooptimizer_copy(
    const void* handle,
    float* positions,
    std::uint64_t position_float_capacity,
    std::uint32_t* indices,
    std::uint64_t index_capacity,
    std::uint32_t* materials,
    std::uint32_t* smoothing,
    std::uint64_t triangle_capacity,
    float* uvs,
    std::uint64_t uv_float_capacity) noexcept {
  if (handle == nullptr || positions == nullptr || indices == nullptr ||
      materials == nullptr || smoothing == nullptr) {
    return 1;
  }
  const auto& result = *static_cast<const NativeMeshResult*>(handle);
  if (position_float_capacity < result.positions.size() ||
      index_capacity < result.indices.size() ||
      triangle_capacity < result.materials.size() ||
      uv_float_capacity < result.uvs.size() ||
      (!result.uvs.empty() && uvs == nullptr)) {
    return 2;
  }
  std::memcpy(positions, result.positions.data(),
              result.positions.size() * sizeof(float));
  std::memcpy(indices, result.indices.data(),
              result.indices.size() * sizeof(std::uint32_t));
  std::memcpy(materials, result.materials.data(),
              result.materials.size() * sizeof(std::uint32_t));
  std::memcpy(smoothing, result.smoothing.data(),
              result.smoothing.size() * sizeof(std::uint32_t));
  if (!result.uvs.empty()) {
    std::memcpy(uvs, result.uvs.data(), result.uvs.size() * sizeof(float));
  }
  return 0;
}

MAXASSET_EXPORT void maxasset_prooptimizer_destroy(void* handle) noexcept {
  delete static_cast<NativeMeshResult*>(handle);
}
