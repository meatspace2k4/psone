CFLAGS = -O2 -Wall -Wno-misleading-indentation -std=c11
SDL_CFLAGS = $(shell pkg-config --cflags sdl2)
SDL_LIBS = $(shell pkg-config --libs sdl2 | sed 's/-lSDL2main//')

SRC = bus.c cpu.c gte.c gpu.c spu.c cdrom.c window.c console.c sio0.c debug.c fork.c

psx: $(SRC) psx.h gauss.inc
	$(CC) $(CFLAGS) $(SDL_CFLAGS) -o $@ $(SRC) $(SDL_LIBS) -lm

gauss.inc: gen_gauss.py ../bootsound/render.py
	python3 gen_gauss.py > $@

clean:
	rm -f psx gauss.inc
