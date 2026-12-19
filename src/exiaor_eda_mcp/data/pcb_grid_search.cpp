// Bounded A* for already-rasterized PCB clearance masks.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <limits>
#include <new>
#include <stdexcept>
#include <queue>
#include <vector>

#ifdef _WIN32
#define GRID_EXPORT __declspec(dllexport)
#else
#define GRID_EXPORT
#endif

struct Node {
    float rank;
    float distance;
    int index;
};

struct Later {
    bool operator()(const Node& a, const Node& b) const {
        if (a.rank != b.rank) return a.rank > b.rank;
        if (a.distance != b.distance) return a.distance < b.distance;
        return a.index > b.index;
    }
};

extern "C" GRID_EXPORT int exiaor_eda_mcp_pcb_grid_search(
    int width, int height, int layers, const uint8_t* blocked, const uint8_t* via_blocked, const uint8_t* guide,
    const int32_t* starts, const float* start_costs, int start_count, const int32_t* goals, int goal_count,
    int diagonal, float via_cost, const float* layer_costs, float timeout_seconds, int32_t* path, int32_t* expanded) try {
    using Clock = std::chrono::steady_clock;
    if (timeout_seconds <= 0) return -1;
    const auto budget = std::chrono::duration_cast<Clock::duration>(std::chrono::duration<float>(timeout_seconds));
    const auto deadline = Clock::now() + budget;
    if (width < 1 || height < 1 || layers < 1 ||
        static_cast<int64_t>(width) * height > std::numeric_limits<int32_t>::max() / layers || start_count < 1 || goal_count < 1) return -2;
    const int plane = width * height;
    const int total = plane * layers;
    const float diagonal_cost = std::sqrt(2.0f);
    int min_x = width, max_x = -1, min_y = height, max_y = -1;
    std::vector<uint8_t> goal_layers(layers, 0);
    std::vector<uint8_t> destination(total, 0);
    for (int i = 0; i < goal_count; ++i) {
        const int index = goals[i];
        if (index < 0 || index >= total) return -2;
        destination[index] = 1;
        goal_layers[index / plane] = 1;
        const int x = index % width, y = (index % plane) / width;
        min_x = std::min(min_x, x);
        max_x = std::max(max_x, x);
        min_y = std::min(min_y, y);
        max_y = std::max(max_y, y);
    }
    float min_layer_cost = *std::min_element(layer_costs, layer_costs + layers);
    auto estimate = [&](int layer, int x, int y) {
        const int dx = std::max({min_x - x, x - max_x, 0});
        const int dy = std::max({min_y - y, y - max_y, 0});
        const float planar = diagonal ? std::max(dx, dy) + (diagonal_cost - 1) * std::min(dx, dy) : dx + dy;
        const float transition = via_cost > 0 && !goal_layers[layer] ? via_cost : 0;
        return planar * min_layer_cost + transition;
    };
    std::vector<float> distances(total, std::numeric_limits<float>::infinity());
    std::vector<int32_t> parents(total, -1);
    std::priority_queue<Node, std::vector<Node>, Later> frontier;
    for (int i = 0; i < start_count; ++i) {
        const int index = starts[i];
        if (index < 0 || index >= total) return -2;
        const float distance = start_costs[i];
        if (distance < distances[index]) {
            distances[index] = distance;
            frontier.push({distance + estimate(index / plane, index % width, (index % plane) / width), distance, index});
        }
    }
    *expanded = 0;
    const int horizontal[] = {1, -1, 0, 0, 1, 1, -1, -1};
    const int vertical[] = {0, 0, 1, -1, 1, -1, 1, -1};
    while (!frontier.empty()) {
        const Node node = frontier.top();
        frontier.pop();
        if (node.distance != distances[node.index]) continue;
        if (destination[node.index]) {
            int length = 0;
            for (int index = node.index; index != -1; index = parents[index]) path[length++] = index;
            std::reverse(path, path + length);
            return length;
        }
        if ((++*expanded & 1023) == 0 && Clock::now() >= deadline) return -1;
        const int layer = node.index / plane, pos = node.index % plane;
        const int x = pos % width, y = pos / width;
        auto offer = [&](int index, int next_layer, int next_x, int next_y, float movement) {
            const float distance = node.distance + movement;
            if (distance < distances[index]) {
                distances[index] = distance;
                parents[index] = node.index;
                frontier.push({distance + estimate(next_layer, next_x, next_y), distance, index});
            }
        };
        for (int i = 0; i < (diagonal ? 8 : 4); ++i) {
            const int dx = horizontal[i], dy = vertical[i];
            const int nx = x + dx, ny = y + dy;
            if (nx < 0 || nx >= width || ny < 0 || ny >= height) continue;
            const int displacement = dy * width + dx;
            const uint8_t occupancy = blocked[node.index + displacement];
            if (occupancy == 1) continue;
            if (i >= 4 && (blocked[node.index + dx] == 1 || blocked[node.index + dy * width] == 1)) continue;
            const float factor = guide && !guide[pos + displacement] ? 2.0f : 1.0f;
            const float congestion = occupancy > 1 ? 1.0f + 0.25f * (occupancy - 1) : 1.0f;
            offer(node.index + displacement, layer, nx, ny,
                  (i >= 4 ? diagonal_cost : 1.0f) * factor * layer_costs[layer] * congestion);
        }
        if (via_cost <= 0 || via_blocked[pos] == 1) continue;
        const float via_congestion = via_blocked[pos] > 1 ? 1.0f + 0.25f * (via_blocked[pos] - 1) : 1.0f;
        for (int next = 0; next < layers; ++next) {
            const int candidate = next * plane + pos;
            if (next != layer && blocked[candidate] != 1) offer(candidate, next, x, y, via_cost * via_congestion);
        }
    }
    return 0;
} catch (const std::bad_alloc&) {
    return -3;
} catch (const std::length_error&) {
    return -3;
}
