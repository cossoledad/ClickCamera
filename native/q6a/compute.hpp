#pragma once
#include <vulkan/vulkan.h>
#include <cstring>
#include <fstream>
#include <iostream>
#include <vector>
#include <stdexcept>

#define VK(call)                                                                                        \
    do {                                                                                                \
        auto rc = (call);                                                                               \
        if (rc != VK_SUCCESS)                                                                           \
            throw std::runtime_error(#call " failed: " + std::to_string(rc));                           \
    } while (false)

class Compute {
    VkInstance instance{};
    VkDevice dev{};
    VkQueue queue{};
    VkBuffer buffer{};
    VkDeviceMemory allocation{};
    VkDescriptorSetLayout layout{};
    VkDescriptorPool pool{};
    VkPipelineLayout pl{};
    VkCommandPool cmds{};
    VkCommandBuffer cmd{};
    std::vector<VkPipeline> pipelines;
    void *ptr{};

  public:
    struct Pass {
        const char *shader;
        uint32_t count;
    };
    Compute(const Compute &) = delete;
    Compute &operator=(const Compute &) = delete;
    void *data() const { return ptr; }
    Compute(size_t bufferBytes, std::initializer_list<Pass> passes) {
        try {
            VkInstanceCreateInfo ii{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
            VK(vkCreateInstance(&ii, nullptr, &instance));
            uint32_t count = 0;
            VK(vkEnumeratePhysicalDevices(instance, &count, nullptr));
            std::vector<VkPhysicalDevice> cards(count);
            VK(vkEnumeratePhysicalDevices(instance, &count, cards.data()));
            VkPhysicalDevice gpu = nullptr;
            for (auto card : cards) {
                VkPhysicalDeviceProperties props;
                vkGetPhysicalDeviceProperties(card, &props);
                if (props.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU &&
                    std::strstr(props.deviceName, "Adreno")) {
                    std::cout << props.deviceName << std::endl;
                    gpu = card;
                    break;
                }
            }
            if (!gpu)
                throw std::runtime_error("Missing Adreno hardware");
            vkGetPhysicalDeviceQueueFamilyProperties(gpu, &count, nullptr);
            std::vector<VkQueueFamilyProperties> queues(count);
            vkGetPhysicalDeviceQueueFamilyProperties(gpu, &count, queues.data());
            uint32_t family = 0;
            while (family < count && !(queues[family].queueFlags & VK_QUEUE_COMPUTE_BIT))
                family++;
            if (family == count)
                throw std::runtime_error("No compute queue");
            float priority = 1;
            VkDeviceQueueCreateInfo qi{
                VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, nullptr, 0, family, 1, &priority};
            VkDeviceCreateInfo di{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, nullptr, 0, 1, &qi};
            VK(vkCreateDevice(gpu, &di, nullptr, &dev));
            vkGetDeviceQueue(dev, family, 0, &queue);

            VkBufferCreateInfo bi{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, nullptr, 0, bufferBytes,
                                  VK_BUFFER_USAGE_STORAGE_BUFFER_BIT};
            VK(vkCreateBuffer(dev, &bi, nullptr, &buffer));
            VkMemoryRequirements req;
            vkGetBufferMemoryRequirements(dev, buffer, &req);
            VkPhysicalDeviceMemoryProperties mem;
            vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
            const auto flags =
                VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
            uint32_t idx = 0;
            for (; idx < mem.memoryTypeCount; idx++)
                if ((req.memoryTypeBits & (1u << idx)) &&
                    (mem.memoryTypes[idx].propertyFlags & flags) == flags)
                    break;
            if (idx == mem.memoryTypeCount)
                throw std::runtime_error("No coherent memory");
            VkMemoryAllocateInfo mi{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, nullptr, req.size, idx};
            VK(vkAllocateMemory(dev, &mi, nullptr, &allocation));
            VK(vkBindBufferMemory(dev, buffer, allocation, 0));
            VK(vkMapMemory(dev, allocation, 0, req.size, 0, &ptr));

            VkDescriptorSetLayoutBinding binding{0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1,
                                                 VK_SHADER_STAGE_COMPUTE_BIT};
            VkDescriptorSetLayoutCreateInfo li{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                               nullptr, 0, 1, &binding};
            VK(vkCreateDescriptorSetLayout(dev, &li, nullptr, &layout));
            VkDescriptorPoolSize poolSize{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
            VkDescriptorPoolCreateInfo pi{
                VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, nullptr, 0, 1, 1, &poolSize};
            VK(vkCreateDescriptorPool(dev, &pi, nullptr, &pool));
            VkDescriptorSetAllocateInfo ai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, nullptr, pool,
                                           1, &layout};
            VkDescriptorSet set;
            VK(vkAllocateDescriptorSets(dev, &ai, &set));
            VkDescriptorBufferInfo buf{buffer, 0, bi.size};
            VkWriteDescriptorSet write{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, nullptr, set, 0, 0, 1,
                                       VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,      nullptr, &buf};
            vkUpdateDescriptorSets(dev, 1, &write, 0, nullptr);

            VkCommandPoolCreateInfo cpi{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, nullptr, 0, family};
            VK(vkCreateCommandPool(dev, &cpi, nullptr, &cmds));
            VkCommandBufferAllocateInfo cai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, nullptr,
                                            cmds, VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1};
            VK(vkAllocateCommandBuffers(dev, &cai, &cmd));
            VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
            VK(vkBeginCommandBuffer(cmd, &begin));

            VkPipelineLayoutCreateInfo pli{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, nullptr, 0, 1,
                                           &layout};
            VK(vkCreatePipelineLayout(dev, &pli, nullptr, &pl));
            pipelines.reserve(passes.size());
            for (auto pass : passes) {
                std::ifstream file(pass.shader, std::ios::binary | std::ios::ate);
                auto bytes = file.tellg();
                if (bytes <= 0 || bytes % 4)
                    throw std::runtime_error("Invalid shader");
                std::vector<uint32_t> code(size_t(bytes) / 4);
                file.seekg(0);
                file.read(reinterpret_cast<char *>(code.data()), bytes);
                VkShaderModuleCreateInfo si{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, nullptr, 0,
                                            size_t(bytes), code.data()};
                VkShaderModule shader;
                VK(vkCreateShaderModule(dev, &si, nullptr, &shader));
                VkComputePipelineCreateInfo ci{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
                ci.layout = pl;
                ci.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                            nullptr,
                            0,
                            VK_SHADER_STAGE_COMPUTE_BIT,
                            shader,
                            "main"};
                VkPipeline pipeline;
                auto status = vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &ci, nullptr, &pipeline);
                vkDestroyShaderModule(dev, shader, nullptr);
                VK(status);
                pipelines.push_back(pipeline);

                vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
                vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &set, 0, nullptr);
                vkCmdDispatch(cmd, (pass.count + 63) / 64, 1, 1);
                VkMemoryBarrier barrier{VK_STRUCTURE_TYPE_MEMORY_BARRIER, nullptr,
                                        VK_ACCESS_SHADER_WRITE_BIT,
                                        VK_ACCESS_HOST_READ_BIT | VK_ACCESS_SHADER_READ_BIT};
                vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                                     VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                                     0, 1, &barrier, 0, nullptr, 0, nullptr);
            }
            VK(vkEndCommandBuffer(cmd));

        } catch (...) {
            release();
            throw;
        }
    }
    void run() {
        VkSubmitInfo sub{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        sub.commandBufferCount = 1;
        sub.pCommandBuffers = &cmd;

        VK(vkQueueSubmit(queue, 1, &sub, VK_NULL_HANDLE));
        VK(vkQueueWaitIdle(queue));
    }
    ~Compute() { release(); }

  private:
    void release() {
        if (dev) {
            if (ptr)
                vkUnmapMemory(dev, allocation);
            vkDestroyCommandPool(dev, cmds, nullptr);
            for (auto pipeline : pipelines)
                vkDestroyPipeline(dev, pipeline, nullptr);
            vkDestroyPipelineLayout(dev, pl, nullptr);
            vkDestroyDescriptorPool(dev, pool, nullptr);
            vkDestroyDescriptorSetLayout(dev, layout, nullptr);
            vkDestroyBuffer(dev, buffer, nullptr);
            vkFreeMemory(dev, allocation, nullptr);
            vkDestroyDevice(dev, nullptr);
        }
        if (instance)
            vkDestroyInstance(instance, nullptr);
    }
};
#undef VK
