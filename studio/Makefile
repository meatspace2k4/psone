# PSone Studio: standalone port of ImHex's UI (Dear ImGui docking + ImPlot + ImHex theme) for the psone emulator.
# Deps: brew install glfw capstone
BREW ?= /opt/homebrew
CXX ?= clang++
ROOT := $(abspath .)
CXXFLAGS = -std=c++20 -O2 -Wall -Wno-unused-parameter -DPSONE_STUDIO_ROOT='"$(ROOT)"' \
  -Isrc -Ithird_party -Ithird_party/imgui -Ithird_party/implot -Ithird_party/backends \
  -I$(BREW)/opt/glfw/include -I$(BREW)/opt/capstone/include
LDFLAGS = -L$(BREW)/opt/glfw/lib -lglfw -L$(BREW)/opt/capstone/lib -lcapstone -framework OpenGL -framework Cocoa -framework IOKit

APP_SRC = src/main.cpp src/core.cpp src/views.cpp src/theme.cpp src/link.cpp
LIB_SRC = third_party/imgui/imgui.cpp third_party/imgui/imgui_draw.cpp third_party/imgui/imgui_tables.cpp \
  third_party/imgui/imgui_widgets.cpp third_party/implot/implot.cpp third_party/implot/implot_items.cpp \
  third_party/backends/imgui_impl_glfw.cpp third_party/backends/imgui_impl_opengl3.cpp
OBJ = $(patsubst %.cpp,build/%.o,$(APP_SRC) $(LIB_SRC))

psone-studio: $(OBJ)
	$(CXX) -o $@ $^ $(LDFLAGS)

build/%.o: %.cpp src/studio.hpp src/link.hpp
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) -c $< -o $@

.PHONY: clean
clean:
	rm -f psone-studio $(OBJ)
