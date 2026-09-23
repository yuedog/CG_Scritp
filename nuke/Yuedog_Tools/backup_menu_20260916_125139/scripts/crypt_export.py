import nuke
import os


def find_read_node(node):
    """
    向上寻找最初Read节点
    """

    visited = set()

    def search(n):

        if n in visited:
            return None

        visited.add(n)

        if n.Class() == "Read":
            return n

        for i in range(n.inputs()):

            inp = n.input(i)

            if inp:
                result = search(inp)

                if result:
                    return result

        return None


    return search(node)



def create_write(node, crypto_node, path):

    write = nuke.nodes.Write()

    write.setInput(0, crypto_node)


    write["file"].setValue(path)

    write["file_type"].setValue("png")

    # PNG 8bit
    write["datatype"].setValue("8 bit")

    write["channels"].setValue("rgba")


    write.setXpos(crypto_node.xpos())
    write.setYpos(crypto_node.ypos()+150)


    return write



def create_crypto_export():


    selected = nuke.selectedNodes()

    if not selected:

        nuke.message(
            "请先选择一个节点"
        )
        return


    current = selected[0]


    read = find_read_node(current)


    if not read:

        nuke.message(
            "没有找到Read节点"
        )
        return



    # 获取Read路径

    filename = read["file"].value()


    folder = os.path.dirname(filename)


    if not folder:

        nuke.message(
            "无法读取路径"
        )
        return



    # 创建文件路径

    mat_path = os.path.join(
        folder,
        "材质.png"
    )

    obj_path = os.path.join(
        folder,
        "物体.png"
    )



    # 创建Cryptomatte Material

    crypto_mat = nuke.nodes.Cryptomatte()

    crypto_mat["crypto_layer"].setValue(
        "crypto_material"
    )


    crypto_mat.setInput(
        0,
        current
    )

    crypto_mat.setXpos(
        current.xpos()+200
    )

    crypto_mat.setYpos(
        current.ypos()-100
    )


    # 创建Cryptomatte Object

    crypto_obj = nuke.nodes.Cryptomatte()

    crypto_obj["crypto_layer"].setValue(
        "crypto_object"
    )


    crypto_obj.setInput(
        0,
        current
    )

    crypto_obj.setXpos(
        current.xpos()+500
    )

    crypto_obj.setYpos(
        current.ypos()-100
    )



    # Write

    write_mat = create_write(
        current,
        crypto_mat,
        mat_path
    )


    write_obj = create_write(
        current,
        crypto_obj,
        obj_path
    )



    write_mat.setXpos(
        crypto_mat.xpos()
    )

    write_obj.setXpos(
        crypto_obj.xpos()
    )


    nuke.message(
        "Cryptomatte输出完成\n\n"
        "材质:\n"+mat_path+
        "\n\n物体:\n"+obj_path
    )



# 注册菜单

menu = nuke.menu("Nuke")

menu.addCommand(
    "Custom/Crypt Export",
    create_crypto_export,
    "ctrl+shift+c"
)